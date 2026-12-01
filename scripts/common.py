"""CSV, JSON and identifiers shared by the package scripts."""
import csv
import hashlib
import json
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
CATEGORIES = ("Retrieval", "Processing/Execution", "Modification", "Control", "Unclassified")
LABEL = {"retrieval": "Retrieval", "processing": "Processing/Execution",
         "modification": "Modification", "unclassified": "Unclassified"}

def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def csv_file(path, rows, fields=None):
    if fields is None:
        if not rows:
            raise ValueError(f"Specify the schema for {path.name}")
        fields = list(rows[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

def json_file(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

def enabled(x):
    return str(x).lower() in ("true", "1")

def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def identifier(*parts):
    return hashlib.sha256("|".join(map(str, parts)).encode("utf-8")).hexdigest()

def keys(r):
    return (r["repository"], int(r["workflow_id"]), int(r.get("run_id", r.get("id"))), int(r["run_attempt"]))

def run_key(parts):
    return ":".join(map(str, parts))

def workflow_key(repo, number, path=""):
    return f"{repo}:{number}" if number else f"{repo}:path:{path}"

def check(condition, description):
    if not condition:
        raise ValueError(description)

