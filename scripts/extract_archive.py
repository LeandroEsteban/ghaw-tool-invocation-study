"""Extract attributable tool calls and transitions from one local agent ZIP."""
import argparse
from pathlib import Path

from common import LABEL, PACKAGE, csv_file, read_csv, sha256

from study_sources.avance4_session import LEGACY_TRANSITIONS, analyze_zip

INVOCATION_FIELDS = (
    "invocation_id", "record_order", "segment", "request_line", "line",
    "complete_line", "batch_size", "tool", "tool_name", "category_original",
    "category", "invocation_outcome",
)
TRANSITION_FIELDS = (
    "from_id", "to_id", "from_tool", "to_tool", "from_name", "to_name",
    "from_category", "to_category", "basis", "order_verified",
)


def extract(archive, key, conclusion, output, expected_sha256=None):
    actual = sha256(archive)
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        raise ValueError("The local archive does not match the expected SHA-256")
    result = analyze_zip(archive, conclusion, key)
    crosswalk = {r["tool"]: r for r in read_csv(PACKAGE / "data/processed/tool_classification.csv")}
    events = {}
    for event in result["events"]:
        label = crosswalk.get(event["tool"], {})
        row = {k: event.get(k) for k in INVOCATION_FIELDS}
        row.update(tool_name=label.get("tool_name", event["tool"]),
                   category_original=LABEL[event["category"]],
                   category=label.get("category", LABEL[event["category"]]))
        events[event["invocation_id"]] = row
    strict = bool(result["rq1_screen"] and result["pair_basis"] != LEGACY_TRANSITIONS)
    edges = []
    for source, target in result["pairs"]:
        a, b = (events[e["invocation_id"]] for e in (source, target))
        edges.append({"from_id":a["invocation_id"],"to_id":b["invocation_id"],
                      "from_tool":a["tool"],"to_tool":b["tool"],"from_name":a["tool_name"],"to_name":b["tool_name"],
                      "from_category":a["category"],"to_category":b["category"],
                      "basis":result["pair_basis"],"order_verified":strict})
    output.mkdir(parents=True,exist_ok=False)
    csv_file(output/"invocations.csv",events.values(),INVOCATION_FIELDS)
    csv_file(output/"transitions.csv",edges,TRANSITION_FIELDS)
    print(f"{result['profile'] or 'unsupported'}: {len(events)} invocations; "
          f"{sum(e['order_verified'] for e in edges)} verified transitions; "
          f"{len(edges)} exported pairs; sha256={actual}")
    return result, events, edges


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive",type=Path)
    parser.add_argument("--run-key",required=True,help="repository:workflow_id:run_id:run_attempt")
    parser.add_argument("--conclusion",required=True)
    parser.add_argument("--sha256")
    parser.add_argument("--output",required=True,type=Path)
    args = parser.parse_args()
    fields = args.run_key.split(":")
    if len(fields)!=4 or "/" not in fields[0] or not all(x.isdecimal() for x in fields[1:]):
        parser.error("Invalid run key")
    key = (fields[0], *(int(x) for x in fields[1:]))
    extract(args.archive,key,args.conclusion,args.output,args.sha256)


if __name__=="__main__":
    main()

