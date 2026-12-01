"""Apply the evidence-based naming and functional crosswalk without changing the units."""
import argparse
from collections import Counter, defaultdict
from pathlib import Path

from common import CATEGORIES, PACKAGE, check, csv_file, enabled, read_csv


def revise(package, rules_file=None):
    data = package / "data/processed"
    meta = package / "data/metadata"
    recovery = {r["tool"]: r for r in read_csv(meta / "identity_recovery.csv")}
    aliases = {key: "/".join((r["definition_provider"], r["interface"], r["original_name"]))
               for key, r in recovery.items()}
    rules = {r["canonical"]: r for r in read_csv(rules_file or meta / "functional_rules.csv")}
    check(set(aliases.values()) == set(rules), "The observed identities and functional rules differ")
    check(all(r["proposed_category"] in CATEGORIES for r in rules.values()), "Invalid functional category")
    calls = read_csv(data / "tool_invocations.csv")
    pairs = read_csv(data / "tool_transitions.csv")
    totals = Counter(r["tool"] for r in calls)
    check(set(totals) == set(aliases), "Tool crosswalk lacks observed identities")
    decisions = {key: rules[alias] for key, alias in aliases.items()}
    for row in calls:
        key = row["tool"]
        original = recovery[key]
        check(row.get("category_original", row["category"]) == original["category_original"],
              "The original invocation category changed")
        row.update(category=decisions[key]["proposed_category"], category_original=original["category_original"],
                   tool_name=original["original_name"], canonical=aliases[key],
                   definition_provider=original["definition_provider"])
    for row in pairs:
        for side in ("from", "to"):
            key = row[f"{side}_tool"]
            row[f"{side}_category"] = decisions[key]["proposed_category"]
            row[f"{side}_category_original"] = recovery[key]["category_original"]
            row[f"{side}_name"] = recovery[key]["original_name"]
    summary = []
    for key, original in recovery.items():
        rule = decisions[key]
        check(int(original["total_calls"]) == totals[key], f"Total changed for {key}")
        summary.append({"tool": key, "category": rule["proposed_category"], "observations": totals[key],
                        "rule": rule["function_evidence"], "independent_review": rule["review_status"],
                        "tool_name": original["original_name"], **{k: v for k, v in original.items() if k != "tool"},
                        "certainty_identity": "verified_original_name", **rule})
    csv_file(data / "tool_invocations.csv", calls)
    csv_file(data / "tool_transitions.csv", pairs)
    csv_file(data / "tool_classification.csv", summary)
    verify_comparability(data)


def verify_comparability(data):
    def context(run):
        return tuple(run[k] for k in ("repository", "workflow_id", "event", "profile"))

    runs = read_csv(data / "runs.csv")
    candidate = [r for r in runs if enabled(r["rq2_candidate"])]
    by_context, by_config = defaultdict(set), defaultdict(set)
    for r in candidate:
        base = context(r)
        by_context[base].add(r["conclusion"])
        if r["configuration_blob_sha"]:
            by_config[base + (r["configuration_blob_sha"],)].add(r["conclusion"])
    rows = []
    for r in candidate:
        base = context(r)
        cfg = r["configuration_blob_sha"]
        has_context = len(by_context[base]) == 2
        has_config = bool(cfg) and len(by_config[base + (cfg,)]) == 2
        check(has_config == enabled(r["rq2"]), f"RQ2 counterpart mismatch in {r['run_key']}")
        if has_config:
            reason = "matched_same_context_and_verified_blob"
        elif has_context:
            reason = "no_opposite_with_same_verified_blob" if cfg else "needs_config_verification"
        else:
            reason = "no_opposite_before_configuration"
        rows.append({k: r[k] for k in ("run_key", "repository", "workflow_id", "workflow_path",
                     "event", "profile", "head_sha", "conclusion", "configuration_blob_sha", "rq2_stratum")} |
                    {"verified_configuration": bool(cfg), "opposite_before_configuration": has_context,
                     "opposite_with_same_verified_blob": has_config, "rq2_audit_reason": reason})
    csv_file(data.parent / "metadata/rq2_candidate_comparability.csv", rows)
    statuses = {r["run_key"]: r for r in rows}
    exclusions = read_csv(data / "excluded_runs.csv")
    for r in exclusions:
        audit = statuses.get(r["run_key"], {})
        r["rq2_audit_reason"] = audit.get("rq2_audit_reason", "")
        r["rq2_configuration_verified"] = audit.get("verified_configuration", "")
    csv_file(data / "excluded_runs.csv", exclusions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=PACKAGE)
    parser.add_argument("--rules", type=Path)
    args = parser.parse_args()
    revise(args.package, args.rules)

