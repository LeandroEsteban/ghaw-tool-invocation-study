"""Sensitivity analyses for RQ1 and RQ2."""
from collections import Counter
from statistics import median
from itertools import pairwise

from analysis import describe, distribution, edges_for, matrix
from common import CATEGORIES, csv_file, enabled, json_file, read_csv

SHELL = "local/execution/shell"
HIGH_VOLUME = {"dotnet/runtime", "dotnet/msbuild"}
MAX_RUN = "39962511789"


def write_sensitivity(package, out, c, summary):
    metadata = package / "data/metadata"
    rq1 = out / "results/rq1"
    rq2 = out / "results/rq2"
    purpose = {r["invocation_id"]: r["purpose_category"] for r in
               read_csv(metadata / "shell_purpose_restricted.csv") if r["purpose_category"]}
    all_profiles = {
        "structured_only": "copilot-session-paired-v1",
        "legacy_only": "copilot-stdio-v1",
    }
    run_subsets = {
        "revised": c.rq1,
        "omit_dotnet_runtime": [r for r in c.rq1 if r["repository"] != "dotnet/runtime"],
        "omit_dotnet_msbuild": [r for r in c.rq1 if r["repository"] != "dotnet/msbuild"],
        "omit_both_high_volume": [r for r in c.rq1 if r["repository"] not in HIGH_VOLUME],
        "omit_809_run": [r for r in c.rq1 if r["run_id"] != MAX_RUN],
        **{k: [r for r in c.rq1 if r["profile"] == v] for k, v in all_profiles.items()},
    }
    filters = {
        "exclude_unclassified": {"Unclassified"},
        "exclude_control": {"Control"},
        "exclude_control_and_unclassified": {"Control", "Unclassified"},
    }
    scenarios = [(name, runs, "category", set(), False) for name, runs in run_subsets.items()]
    scenarios += [(name, c.rq1, "category", filt, False) for name, filt in filters.items()]
    scenarios += [("baseline_taxonomy", c.rq1, "category_original", set(), False),
                  ("restricted_shell_purpose_overlay", c.rq1, "category", set(), True)]
    freq, edges_matrix, overview = [], [], []
    purpose_counts = Counter(purpose.values())
    for name, runs, field, excluded, use_purpose in scenarios:
        calls = {r["run_key"]: [
            dict(x, category=purpose.get(x["invocation_id"], x[field]) if use_purpose else x[field])
            for x in c.events[r["run_key"]] if x[field] not in excluded] for r in runs}
        edges = []
        for e in edges_for(runs, c):
            a, b = (e["from_category"], e["to_category"]) if field == "category" else (
                e["from_category_original"], e["to_category_original"])
            if a in excluded or b in excluded:
                continue
            if use_purpose:
                a, b = purpose.get(e["from_id"], a), purpose.get(e["to_id"], b)
            edges.append(dict(e, from_category=a, to_category=b))
        shell_shell = sum(e["from_tool"] == e["to_tool"] == SHELL for e in edges)
        tool_distribution = distribution(runs, calls, "tool")
        leading = tool_distribution[0]
        totals = sum(x["count"] for x in tool_distribution)
        sequence_runs = len({e["run_key"] for e in edges})
        overview.append({"scenario":name,"runs":len(runs),"repositories":len({r["repository"] for r in runs}),
                         "invocations":totals,"distinct_tools":len(tool_distribution),
                         "leading_tool":c.tool_name(leading["level"]),"leading_tool_calls":leading["count"],
                         "leading_tool_share":leading["share_pooled"],"sequence_runs":sequence_runs,
                         "pairs":len(edges),"shell_to_shell":shell_shell,
                         "shell_to_shell_share":shell_shell / len(edges) if edges else None})
        freq.extend({"scenario":name,"invocation_denominator":totals,**r}
                    for r in distribution(runs, calls, "category", CATEGORIES))
        edges_matrix.extend({"scenario":name,"pair_denominator":len(edges),"sequence_runs":sequence_runs,**r}
                            for r in matrix(edges, "category", CATEGORIES))
    csv_file(rq1 / "frequencies/sensitivity_revision.csv", freq)
    csv_file(rq1 / "frequencies/sensitivity_overview.csv", overview)
    csv_file(rq1 / "transitions/sensitivity_revision.csv", edges_matrix)
    csv_file(rq1 / "frequencies/shell_purpose_restricted.csv",
             [{"category":k,"calls":v,"subset_denominator":sum(purpose_counts.values())}
              for k,v in sorted(purpose_counts.items())])
    for status in ("success", "failure"):
        runs = [r for r in c.rq2 if r["conclusion"] == status]
        sequenced = [r for r in runs if enabled(r["rq2_order"])]
        stats, mats = [], []
        for name, categories in {"revised":set(), **filters}.items():
            e = [e for e in edges_for(sequenced,c) if not {e["from_category"],e["to_category"]} & categories]
            calls = {r["run_key"]:[a for a in c.events[r["run_key"]] if a["category"] not in categories] for r in runs}
            den = sum(map(len,calls.values()))
            stats.extend({"scenario":name,"invocation_denominator":den,**x}
                         for x in distribution(runs,calls,"category",CATEGORIES))
            mats.extend({"scenario":name,"pair_denominator":len(e),**x} for x in matrix(e,"category",CATEGORIES))
        csv_file(rq2 / status / "sensitivity_category.csv", stats)
        csv_file(rq2 / "transitions" / status / "sensitivity_category.csv", mats)
    q = summary["rq2"]
    deltas = read_csv(rq2 / "comparisons/within_stratum_differences.csv")
    sc = []
    for i, success in enumerate(q["statistics"]["success"]):
        failure = q["statistics"]["failure"][i]
        if success["median"] is None or failure["median"] is None:
            continue
        diff = [float(x["delta_failure_minus_success"]) for x in deltas
                if x["metric"] == success["metric"] and x["delta_failure_minus_success"]]
        sc.append({"metric":success["metric"],"success_n":success["n"],"failure_n":failure["n"],
                   "success_pooled_median":success["median"],"failure_pooled_median":failure["median"],
                   "pooled_median_difference_failure_minus_success":failure["median"]-success["median"],
                   "within_stratum_median_difference":median(diff) if diff else None,
                   "strata":len(diff),"positive":sum(x>0 for x in diff),"negative":sum(x<0 for x in diff),
                   "equal":sum(x==0 for x in diff)})
    csv_file(rq2 / "comparisons/grouped_vs_stratified.csv", sc)
    batch = read_csv(metadata / "request_batches.csv")
    boundary = read_csv(metadata / "ordered_batch_boundaries.csv")
    strict = [r for r in boundary if not enabled(r["involves_multi"])]
    complement = [r for r in boundary if enabled(r["involves_multi"])]
    inside = read_csv(metadata / "temporal_links_within_batch.csv")
    json_file(rq1 / "sequences/batch_analysis.json",
              {"structured_runs":len({r["run_key"] for r in batch}),"request_batches":len(batch),
               "multi_tool_batches":sum(int(r["n_calls"])>1 for r in batch),
               "boundaries_supported_in_both_sources":len(boundary),"strict_singleton_boundaries":len(strict),
               "complementary_boundaries_involving_multi":len(complement),
               "runs_with_complementary_boundaries":len({r["run_key"] for r in complement}),
               "within_batch_finish_before_start_links":len(inside)})
    write_strata(out,c)
    write_coverage(out,c)


def write_coverage(out,c):
    rows = []
    for r in c.rq1:
        key = r["run_key"]
        edges = {(x["from_id"],x["to_id"]) for x in c.verified[key]}
        counts = Counter()
        for a,b in pairwise(c.events[key]):
            if (a["invocation_id"],b["invocation_id"]) in edges:
                counts["verified"] += 1
            elif r["profile"]=="copilot-stdio-v1":
                counts["legacy_visual"] += 1
            elif a["batch_size"]!="1" or b["batch_size"]!="1":
                counts["involves_multi_request"] += 1
            else:
                counts["other_unverified"] += 1
        rows.append({"run_key":key,"profile":r["profile"],"invocations":len(c.events[key]),
                     "adjacent_in_record_order":sum(counts.values()),
                     **{k:counts[k] for k in ("verified","legacy_visual","involves_multi_request","other_unverified")}})
    csv_file(out / "results/rq1/sequences/adjacency_reconciliation.csv", rows)
    by_lot = Counter((r["source_store"],r["sample_batch"],v) for r in c.runs
                     for v in (["attempted"] + ["saved"]*(r["artifact_state"]=="saved") +
                               ["rq1"]*enabled(r["rq1"]) + ["rq2"]*enabled(r["rq2"])))
    scopes = sorted({k[:2] for k in by_lot})
    csv_file(out / "results/general/acquisition_batches.csv", [
        {"source_store":a,"sample_batch":b,**{k:by_lot[a,b,k] for k in ("attempted","saved","rq1","rq2")}}
        for a,b in scopes])
    conclusions = Counter((x["conclusion"],v) for x in c.runs for v in
                          (["attempted"] + ["saved"]*(x["artifact_state"]=="saved") +
                           ["rq1"]*enabled(x["rq1"]) + ["rq2"]*enabled(x["rq2"])))
    conclusions.update((r["conclusion"], "enumerated") for r in c.runs)
    conclusions.update((r["conclusion"], "enumerated") for r in c.excluded if not enabled(r["acquired"]))
    statuses = sorted({k for k,_ in conclusions})
    csv_file(out / "results/general/conclusions_by_cohort.csv", [
        {"conclusion":a,**{k:conclusions[a,k] for k in ("enumerated","attempted","saved","rq1","rq2")}} for a in statuses])
    counts = Counter(("attempted" if enabled(r["acquired"]) else "not_attempted", r["reason_rq1"])
                     for r in c.excluded if enabled(r["excluded_rq1"]))
    csv_file(out / "results/general/exclusions_rq1.csv",[
        {"scope":scope,"reason":cause,"run_attempts":n} for (scope,cause),n in sorted(counts.items())])


def write_strata(out,c):
    export = out / "results/rq2/comparisons"
    summaries = read_csv(export / "within_stratum_differences.csv")
    labels = {r["rq2_stratum"]: r for r in c.rq2}
    metrics = {metric: {r["rq2_stratum"]: r for r in summaries if r["metric"] == metric}
               for metric in ("distinct_tools","orderable_pairs","longest_verified_chain","tool_repeat","category_repeat")}
    rows = []
    for r in summaries:
        if r["metric"] != "invocations":
            continue
        key = r["rq2_stratum"]
        row = dict(r, workflow_path=labels[key]["workflow_path"], profile=labels[key]["profile"])
        for metric, lookup in metrics.items():
            item = lookup[key]
            for val in ("success_n","failure_n","success_median","failure_median","delta_failure_minus_success"):
                row[f"{metric}_{val}"] = item[val]
        rows.append(row)
    csv_file(export / "strata_table_complete.csv",rows)
