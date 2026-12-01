"""Rebuild publication-safe inputs from the two restricted, offline stores."""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
import re
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from common import (PACKAGE, LABEL, check, csv_file, enabled, identifier, json_file, keys,
                    read_csv, read_json, run_key, sha256, workflow_key)

from study_sources import avance4_collect as collector
from study_sources.avance4_collect import local_name
from study_sources.avance4_consolidate import inspect
from study_sources.avance4_session import LEGACY_TRANSITIONS
from study_sources.avance3_pipeline import ANSI, MCP, SHELL

BASE_PLANS = ("batch-main.json", "batch-recent.json", "batch-compatible.json")
SCREEN_NAMES = ("screen-22-65.json", "screen-65-86.json")
SHA40 = re.compile(r"[a-f0-9]{40}\Z")
MEMBER_GROUPS = {
    "agent_trace": {"agent-stdio.log", "agent-session.jsonl", "events.jsonl"},
    "rpc": {"rpc-messages.jsonl"},
    "mcp": {"github.log", "safeoutputs.log", "tools.json", "stderr.log"},
    "gateway": {"mcp-gateway.log", "start-gateway.log", "gateway.md"},
    "configuration": {"awf-config.json", "policy-manifest.json"},
    "agent_output": {"agent_output.json", "safeoutputs.jsonl", "agent_usage.json"},
}

def config_index(base, extra):
    configurations = {}
    prior = read_json(base / "rq2-configs.json")["configs"]
    followup = [read_json(path) for path in sorted((extra / "configuraciones").glob("*.json"))]
    for row in prior + followup:
        sha = row.get("sha", row.get("blob", ""))
        if not SHA40.fullmatch(sha or ""):
            continue
        key = tuple(row[k] for k in ("repository", "workflow_path", "head_sha"))
        check(configurations.setdefault(key, sha) == sha, f"Conflicting lockfile blobs for {key[:2]}")
    return configurations

def clean_member(path):
    return not path.startswith(("/", "\\")) and "\\" not in path and ":" not in path and ".." not in PurePosixPath(path).parts

def archive_index(raw, row, receipt, path):
    asset = receipt["agent_artifact"]
    flags = Counter()
    if asset["state"] == "saved":
        with ZipFile(raw / path / "agent.zip") as archive:
            all_files = [f for f in archive.infolist() if not f.is_dir()]
            flags["zip_members"] = len(all_files)
            filenames = {f.filename for f in all_files if clean_member(f.filename)}
            flags["unsafe_or_duplicate_members"] = len(all_files) - len(filenames)
            for tag, names in MEMBER_GROUPS.items():
                flags[tag] = sum(PurePosixPath(f).name in names for f in filenames)
    return {"run_key": row["run_key"], "source_store": row["source_store"],
            "receipt_ref": f"raw/{path}/acquisition.json", "receipt_sha256": sha256(raw / path / "acquisition.json"),
            "archive_ref": f"raw/{path}/agent.zip" if asset["state"] == "saved" else "",
            "artifact_id": receipt.get("artifact_id"), "artifact_state": asset["state"],
            "size_bytes": asset.get("size_in_bytes"), "sha256": asset.get("sha256"),
            "published_digest_verified": asset.get("published_digest_verified"), "acquired_at_utc": receipt["acquired_at_utc"],
            "job_metadata_state": receipt["jobs"]["state"], "job_logs_zip": (raw / path / "job-logs.zip").is_file(),
            **{name: flags[name] if asset["state"] == "saved" else None
               for name in ("zip_members", "unsafe_or_duplicate_members", *MEMBER_GROUPS)}}

def verify_sample(runs, events, roots):
    """Read source lines directly in a fixed stratified sample, without exporting payloads."""
    groups = defaultdict(list)
    for row in runs:
        if row["rq1"] or row["rq2"]:
            groups[(row["source_store"], row["profile"], row["conclusion"])].append(row)
    records = []
    for group in sorted(groups):
        ordered = sorted(groups[group], key=lambda row: identifier("auditoria-25-v1", row["run_key"]))
        for run in ordered[:3]:
            sample = sorted(events[run["run_key"]], key=lambda e: identifier("auditoria-25-v1", e["invocation_id"]))[:3]
            archive_path = roots[run["source_store"]] / run["archive_ref"]
            with ZipFile(archive_path) as archive:
                raw = archive.read(run["trace_member"])
            check(hashlib.sha256(raw).hexdigest() == run["trace_sha256"], "Audit: trace hash differs")
            lines = raw.decode("utf-8-sig").splitlines()
            for event in sample:
                line = lines[event["line"] - 1]
                if run["profile"] == "copilot-session-paired-v1":
                    actual = json.loads(line)
                    request = json.loads(lines[event["request_line"] - 1])
                    call_id = actual["data"]["toolCallId"]
                    check(actual["type"] == "tool.execution_start", "Audit: invalid start type")
                    check(request["type"] == "assistant.message", "Audit: invalid request type")
                    check(any(c.get("toolCallId") == call_id for c in request["data"]["toolRequests"]),
                          "Audit: call ID absent from assistant request")
                    check(identifier(*keys(run), call_id) == event["invocation_id"], "Audit: event ID differs")
                    if event["complete_line"]:
                        completion = json.loads(lines[event["complete_line"] - 1])
                        check(completion["type"] == "tool.execution_complete" and completion["data"]["toolCallId"] == call_id,
                              "Audit: invalid completion")
                        check((completion["data"]["success"] is True) == (event["invocation_outcome"] == "success"),
                              "Audit: completion outcome differs")
                    basis = "jsonl_request_start_completion"
                else:
                    head = ANSI.sub("", line).split(" · ", 1)[0]
                    check(bool(MCP.fullmatch(head) or SHELL.fullmatch(head)), "Audit: invalid stdio header")
                    check(identifier(*keys(run), "stdio", event["line"]) == event["invocation_id"], "Audit: stdio ID differs")
                    basis = "stdio_header"
                records.append({"run_key": run["run_key"], "source_store": run["source_store"], "profile": run["profile"],
                                "conclusion": run["conclusion"], "trace_member": run["trace_member"],
                                "invocation_id": event["invocation_id"], "request_line": event["request_line"],
                                "line": event["line"], "complete_line": event["complete_line"],
                                "basis": basis, "result": "verified_technical", "independent_review": "pending"})
    return records

def build(base, extra, out):
    roots = {"etapa3": base, "ampliacion": extra}
    screen_paths = [base / "screen-00-22.json", *(extra / n for n in SCREEN_NAMES)]
    screens = [read_json(p) for p in screen_paths]
    roster = read_csv(extra / "repositorios-25.csv")
    repos = {r["repositorio"]: r for r in roster}
    check(len(roster) == len(repos) == 25, "The fixed roster must contain 25 unique repositories")
    summary = read_json(extra / "resumen-ampliacion.json")
    collector.HISTORICAL = PACKAGE / "data/metadata/pilot_run_ids.json"
    groups = collector.candidates(screen_paths)
    scope = [r for rows in groups.values() for r in rows if r["repository"] in repos]
    all_candidates = {keys(r): r for r in scope}
    check(len(scope)==len(all_candidates), "Duplicate run key in the frozen inventory")
    paths = {}
    for source in screens:
        for repo in source["repositories"]:
            if repo["repository"] not in repos:
                continue
            for workflow in repo["paths"]:
                k = workflow_key(repo["repository"], workflow.get("workflow_id"), workflow["path"])
                check(k not in paths, "Duplicate workflow key in registry")
                paths[k] = {"workflow_key": k, "repository": repo["repository"], "workflow_id": workflow.get("workflow_id"),
                            "workflow_path": workflow["path"], "catalog_engine": workflow["catalog_engine"],
                            "catalog_lock_blob": workflow["catalog_lock_sha"], "catalog_state": workflow["catalog_state"],
                            "workflow_state": workflow.get("workflow_state", ""), "api_total_count": workflow.get("api_total_count"),
                            "listed_count": workflow.get("listed_count"), "listing_reached_1000": workflow.get("listed_count") == 1000}
    plans = {}
    for name, label in zip(BASE_PLANS, ("primary", "recent_supplement", "compatible_supplement")):
        plan = read_json(base / name)
        for run_id in plan["selected"]:
            check(run_id not in plans, "Duplicate run in historical cohort plan")
            plans[run_id] = label
    decisions = defaultdict(set)
    for decision in sorted((extra / "decisiones").glob("*.json")):
        d = read_json(decision)
        decisions[d["run_id"]].add(d["batch"])
    decisions[39199635262].add("contraparte_exacta_rq2")
    historical = {keys(r): r for r in read_csv(PACKAGE / "data/metadata/historical_extraction_control.csv") if r["repository"] in repos}
    baseline_rq2 = read_csv(extra / "comparaciones-rq2.csv")
    configurations = config_index(base, extra)
    published_pairs = {(int(r["run_fallido"]), int(r["run_exitoso"])): r for r in baseline_rq2}

    for r in baseline_rq2:
        matches = [c for k, c in all_candidates.items() if k[2] in (int(r["run_fallido"]), int(r["run_exitoso"]))]
        check(len(matches) == 2, "A preserved RQ2 counterpart is outside the inventory")
        for match in matches:
            cfg_key = (match["repository"], match["path"], match["head_sha"])
            check(configurations.setdefault(cfg_key, r["sha_configuracion"]) == r["sha_configuracion"],
                  "Contradictory confirmed configuration")

    run_rows, trace_rows = [], []
    events, pairs = defaultdict(list), defaultdict(list)
    excluded = []
    old_controls = Counter()
    for parts, run in sorted(all_candidates.items()):
        path = local_name(run)
        found = [source for source, root in roots.items() if (root / "raw" / path / "acquisition.json").is_file()]
        check(len(found) < 2 and workflow_key(*parts[:2]) in paths, "Duplicate receipt or unlinked workflow")
        if not found:
            excluded.append({"run_key": run_key(parts), "repository": parts[0], "workflow_id": parts[1], "run_id": parts[2],
                             "run_attempt": parts[3], "conclusion": run["conclusion"], "created_at_utc": run["created_at"],
                             "acquired": False, "excluded_rq1": True, "excluded_rq2": True,
                             "reason_rq1": run["candidate_reason"] or "not_acquired",
                             "reason_rq2": run["candidate_reason"] or "not_acquired"})
            continue
        source = found[0]
        raw = roots[source] / "raw"
        result, ev, pr = inspect(run, raw)
        check(not run["candidate_reason"], "Acquired attempt was ineligible in the frozen inventory")
        if source == "etapa3":
            original = historical[parts]
            check(enabled(original["rq1_screen"]) == result["rq1_screen"] and
                  str(result.get("observed_calls") if result.get("observed_calls") is not None else "") == original["observed_calls"]
                  and result["failure_boundary"] == original["failure_boundary"],
                  f"Historical extraction drift at run {parts[2]}")
            old_controls["runs_stage3_recomputed"] += 1

        fields = ("repository", "workflow_id", "run_id", "run_attempt", "workflow_path", "ghawh_id", "event",
                  "head_sha", "conclusion", "run_url", "artifact_id", "expires_at", "acquired_at_utc", "artifact_state",
                  "artifact_sha256", "artifact_bytes", "published_digest_verified", "profile", "trace_member",
                  "trace_sha256", "native_member", "native_sha256", "session_state", "native_state",
                  "native_correspondence", "quality_flags", "failure_boundary", "failure_causes", "classification_source",
                  "failure_timing", "failure_runtime_line", "first_invocation_utc", "failed_job_id",
                  "failed_step_number", "failed_step_started_at", "outcome_group", "observed_calls", "observed_pairs",
                  "parallel_batches", "zero_verified_screen", "rq1_screen", "orderable_pairs_screen", "rq2_candidate")
        rq1 = bool(result["rq1_screen"] and (source == "etapa3" or
                   (repos[run["repository"]]["procedencia"] == "ampliacion_sondeo_reciente"
                    and int(repos[run["repository"]]["run_evidencia"]) == run["id"]
                    and "cobertura_reciente" in decisions[run["id"]])))
        cfg = configurations.get((run["repository"], run["path"], run["head_sha"]), "")
        for field in ("trace_member", "native_member"):
            check(not result.get(field) or clean_member(result[field]), "Unsafe trace member for public export")
        r = {key: result.get(key) for key in fields}
        r.update(run_key=run_key(parts), workflow_key=workflow_key(*parts[:2]), source_store=source,
                 created_at_utc=run["created_at"], updated_at_utc=run["updated_at"], status=run["status"],
                 sample_batch=plans.get(run["id"], "") if source == "etapa3" else "|".join(sorted(decisions[run["id"]])),
                 archive_ref=f"raw/{path}/agent.zip" if result["artifact_state"] == "saved" else "",
                 configuration_blob_sha=cfg, rq1=rq1, rq1_order=rq1 and result["orderable_pairs_screen"],
                 rq2=False, rq2_order=False, rq2_stratum="", task_outcome="not_evaluated",
                 independent_review="pending")
        receipt = read_json(raw / path / "acquisition.json")
        trace_rows.append(archive_index(raw, r, receipt, path))
        run_rows.append(r)
        k = r["run_key"]
        for e in ev:
            events[k].append({"run_key": k, "repository": parts[0], "workflow_id": parts[1],
                              "run_id": parts[2], "run_attempt": parts[3], "source_store": source,
                              "artifact_id": r["artifact_id"], "archive_ref": r["archive_ref"], "trace_member": r["trace_member"],
                              "trace_sha256": r["trace_sha256"], "profile": r["profile"],
                              **{field: e.get(field) for field in ("invocation_id","request_line","line","complete_line",
                                                               "segment","record_order","batch_size","tool","invocation_outcome")},
                              "category": LABEL[e["category"]]})
        for left, right in pr:
            pairs[k].append({"run_key": k, "repository": parts[0], "workflow_id": parts[1], "run_id": parts[2],
                             "run_attempt": parts[3], "segment": left["segment"],
                             "from_id": left["invocation_id"], "to_id": right["invocation_id"],
                             "from_line": left["line"], "to_line": right["line"],
                             "from_tool": left["tool"], "to_tool": right["tool"],
                             "from_category": LABEL[left["category"]], "to_category": LABEL[right["category"]],
                             "basis": result.get("pair_basis", ""), "order_verified": bool(
                                 result["orderable_pairs_screen"] and result.get("pair_basis") != LEGACY_TRANSITIONS)})
    possible = defaultdict(list)
    for r in run_rows:
        if r["rq2_candidate"] and r["configuration_blob_sha"]:
            possible[tuple(r[k] for k in ("repository", "workflow_id", "event", "profile", "configuration_blob_sha"))].append(r)
    paired = []
    for stratum, members in sorted(possible.items()):
        if {r["conclusion"] for r in members} != {"success", "failure"}:
            continue
        name = identifier(*stratum)[:16]
        groups_status = {status: [r for r in members if r["conclusion"] == status] for status in ("success", "failure")}
        common_order = all(any(r["orderable_pairs_screen"] for r in v) for v in groups_status.values())
        for r in members:
            r.update(rq2=True, rq2_order=bool(common_order and r["orderable_pairs_screen"]), rq2_stratum=name)
        for f in groups_status["failure"]:
            for s in groups_status["success"]:
                pair = (f["run_id"], s["run_id"])
                paired.append({"rq2_stratum": name, "repository": f["repository"], "workflow_id": f["workflow_id"],
                               "workflow_path": f["workflow_path"], "event": f["event"], "profile": f["profile"],
                               "configuration_blob_sha": f["configuration_blob_sha"],
                               "failure_run_key": f["run_key"], "success_run_key": s["run_key"],
                               "failure_run_url": f["run_url"], "success_run_url": s["run_url"],
                               "same_head_sha": f["head_sha"] == s["head_sha"],
                               "both_with_order": f["rq2_order"] and s["rq2_order"],
                               "documented_in_scout": pair in published_pairs})
    check(len([r for r in run_rows if r["rq1"]]) == summary["runs_rq1_evidencia_cohorte"], "RQ1 cohort disagrees with the frozen inventory")
    check(set(published_pairs).issubset({(int(r["failure_run_key"].split(":")[-2]), int(r["success_run_key"].split(":")[-2]))
          for r in paired}), "Lost a comparison from the scouting ledger")
    for r in run_rows:
        if r["rq1"] and r["rq2"]:
            continue
        q1 = "" if r["rq1"] else (r["artifact_state"] if r["artifact_state"] != "saved"
            else "targeted_followup_outside_rq1" if r["rq1_screen"]
            else r["quality_flags"] or r["outcome_group"] or "coverage_insufficient")
        q2 = "" if r["rq2"] else ("activity_outcome_or_coverage_insufficient" if not r["rq2_candidate"]
            else "configuration_unverified" if not r["configuration_blob_sha"]
            else "opposite_conclusion_missing_in_same_stratum")
        excluded.append({"run_key": r["run_key"], "repository": r["repository"], "workflow_id": r["workflow_id"],
                         "run_id": r["run_id"], "run_attempt": r["run_attempt"], "conclusion": r["conclusion"],
                         "created_at_utc": r["created_at_utc"], "acquired": True, "excluded_rq1": not r["rq1"],
                         "excluded_rq2": not r["rq2"], "reason_rq1": q1, "reason_rq2": q2})
    archive_by_key = {r["run_key"]: r for r in trace_rows}
    storage_counts = {}
    for source, store in roots.items():
        receipts = [read_json(path) for path in sorted((store / "raw").glob("*/acquisition.json"))]
        eligible = {(r["repository"], r["run_id"], r["run_attempt"]) for r in receipts if r["repository"] in repos}
        reconstructed = {(r["repository"], r["run_id"], r["run_attempt"])
                         for r in run_rows if r["source_store"] == source}
        check(eligible == reconstructed, f"Some in-scope receipts were not reconstructed from {source}")
        storage_counts[source] = {"all_receipts": len(receipts), "in_scope": len(eligible),
                                  "outside_25_repositories": len(receipts) - len(eligible)}
    repository_rows, workflow_rows = [], []
    for repo, row in sorted(repos.items()):
        rs = [r for r in run_rows if r["repository"] == repo]
        listed = sum(k[0] == repo for k in all_candidates)
        repository_rows.append({"repository": repo, "catalog_rank_zero_based": row["rango_catalogo"],
                                "selection": row["procedencia"], "scout_anchor_run_id": row["run_evidencia"],
                                "listed_attempts": listed, "acquisition_attempted": len(rs),
                                "artifact_saved": sum(r["artifact_state"] == "saved" for r in rs),
                                "rq1_runs": sum(r["rq1"] for r in rs), "rq1_order_runs": sum(r["rq1_order"] for r in rs),
                                "rq2_success": sum(r["rq2"] and r["conclusion"] == "success" for r in rs),
                                "rq2_failure": sum(r["rq2"] and r["conclusion"] == "failure" for r in rs)})
    for k, p in sorted(paths.items()):
        rs = [r for r in run_rows if r["workflow_key"] == k]
        workflow_rows.append({**p, "acquisition_attempted": len(rs), "rq1_runs": sum(r["rq1"] for r in rs),
                              "rq1_order_runs": sum(r["rq1_order"] for r in rs), "rq2_runs": sum(r["rq2"] for r in rs)})
    all_events = [e for group in events.values() for e in group]
    all_pairs = [p for group in pairs.values() for p in group]
    tool_counts = Counter((e["tool"], e["category"]) for e in all_events)
    cls_fields = ({'tool':tool, 'category':cat, 'observations':cnt,
                  'rule': 'interface_codebook' if cat != 'Unclassified' else 'control_or_identity_pending',
                  'independent_review': 'pending'} for (tool, cat), cnt in sorted(tool_counts.items()))
    failures = [{key: r[key] for key in ("run_key", "repository", "workflow_id", "run_id", "run_attempt",
                 "conclusion", "profile", "failure_boundary", "failure_causes", "classification_source",
                 "failure_timing", "failure_runtime_line", "first_invocation_utc", "failed_job_id", "failed_step_number",
                 "failed_step_started_at", "observed_calls", "rq2", "independent_review")} for r in run_rows if r["conclusion"]=="failure"]
    quality = [{"run_key": r["run_key"], "artifact_state": r["artifact_state"], "profile": r["profile"],
                "digest_verified": r["published_digest_verified"], "trace_state": r["session_state"],
                "native_correspondence": r["native_correspondence"], "flags": r["quality_flags"],
                "order_verified": r["orderable_pairs_screen"], "zero_verified": r["zero_verified_screen"],
                "instrumental_calls": r["observed_calls"], "rq1": r["rq1"], "rq2": r["rq2"],
                "duplicate_or_unsafe_members": archive_by_key[r["run_key"]]["unsafe_or_duplicate_members"],
                "independent_review": "pending"} for r in run_rows]
    for name, rows in {
        "repositories": repository_rows, "workflows": workflow_rows, "runs": run_rows,
        "tool_invocations": all_events, "tool_transitions": all_pairs, "tool_classification": list(cls_fields),
        "failure_classification": failures, "excluded_runs": sorted(excluded,key=lambda x:x["run_key"]), "data_quality": quality,
    }.items():
        csv_file(out / "data" / "processed" / f"{name}.csv", rows)
    csv_file(out / "data/metadata/originals_index.csv", trace_rows)
    csv_file(out / "data/metadata/rq2_evidence.csv", paired)
    audit = verify_sample(run_rows, events, roots)
    q = [r for r in run_rows if r["acquired_at_utc"]]
    source_info = [{"source": "etapa3", "file": screen_paths[0].name, "sha256": sha256(screen_paths[0])},
                   *[{"source": "ampliacion", "file": p.name, "sha256": sha256(p)} for p in screen_paths[1:]]]
    for name in ("repositorios-25.csv","comparaciones-rq2.csv","resumen-ampliacion.json"):
        source_info.append({"source":"ampliacion", "file":name,"sha256":sha256(extra/name)})
    source_info.extend({"source": "etapa3", "file": name, "sha256": sha256(base / name)}
                       for name in (*BASE_PLANS, "rq2-configs.json", "catalog.json"))
    parser_files = ["avance3_pipeline.py", "avance4_session.py", "avance4_consolidate.py", "avance4_collect.py"]
    parser_refs = [{"source":"study_repository","file":f"scripts/{name}", "sha256":sha256(PACKAGE / "scripts/study_sources" / name)}
                   for name in parser_files]
    acq_dates = sorted(r["acquired_at_utc"] for r in q)
    info = {"catalog_revision": summary["revision_catalogo"], "listed_window_utc": summary["ventana_utc"],
            "screened_repositories": summary["repos_revisados"], "selection_sources": source_info,
            "parser_sources": parser_refs,
            "acquisition_min_utc": acq_dates[0], "acquisition_max_utc": acq_dates[-1],
            "historical_recomputed": old_controls["runs_stage3_recomputed"], "source_receipt_scope": storage_counts,
            "trace_events_checked": len(audit), "trace_runs_checked":len({r["run_key"] for r in audit}),
            "private_originals": {"attempt_receipts":len(trace_rows),"saved_zips":sum(bool(r["archive_ref"]) for r in trace_rows),
                                  "compressed_bytes": sum(r["size_bytes"] or 0 for r in trace_rows),
                                  "largest_bytes":max(r["size_bytes"] or 0 for r in trace_rows)},
            "scout_reference_rq2":{"failure":summary["fallos_compatibles"],"success":summary["exitos_compatibles"],
                                   "strata":summary["estratos_compatibles"]},"pilot_tag":"etapa2",
            "pilot_commit":"c70a9816d068075c972d8c343edbd4be57a4f955"}
    packaged = read_json(PACKAGE / "data/metadata/provenance.json")
    info["catalog_attribution"] = packaged["catalog_attribution"]
    json_file(out / "data/metadata/provenance.json", info)
    print(info)
    print("RQ2 counts", Counter(r["conclusion"] for r in run_rows if r["rq2"]), len({r["rq2_stratum"] for r in run_rows if r["rq2"]}))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage3", required=True, type=Path)
    parser.add_argument("--extension", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build(args.stage3, args.extension, args.output)

