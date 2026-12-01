"""Smoke-test the archived parser with synthetic structured and legacy traces."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from extract_archive import extract


def event(kind, **data):
    return {"type":kind, "data":data}


def jsonl(events):
    return "".join(json.dumps(e) + "\n" for e in events)


def make_structured(path):
    records = []
    for batch in (("bash",),("view",),("skill","rg"),("task",)):
        offset = len(records)
        items = [(f"demo-{offset}-{i}",name) for i,name in enumerate(batch)]
        records.append(event("assistant.message",toolRequests=[
            {"toolCallId":cid,"name":name} for cid,name in items]))
        records.extend(event("tool.execution_start",toolCallId=cid,toolName=name) for cid,name in items)
        records.extend(event("tool.execution_complete",toolCallId=cid,success=True) for cid,_ in items)
    with ZipFile(path,"w") as z:
        projection = event("session.init",sourceEngine="copilot",sessionId="synthetic-session")
        native = event("session.start",sessionId="synthetic-session")
        z.writestr("agent-session.jsonl",jsonl([
            projection,*records,event("session.shutdown"),event("agent.execution",exitCode=0)]))
        z.writestr("session/events.jsonl",jsonl([native,*records]))


def make_legacy(path):
    with ZipFile(path,"w") as z:
        z.writestr("agent-stdio.log",
                   "[copilot-harness] Starting Copilot\n"
                   "● search_issues (MCP: github)\n"
                   "● synthetic command (shell)\n"
                   "[copilot-harness] Success on attempt 1\n")


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        structured = root/"structured-synthetic.zip"
        legacy = root/"legacy-synthetic.zip"
        make_structured(structured)
        make_legacy(legacy)
        first, events, pairs = extract(structured,("example/demo",1,2,1),"success",root/"structured-output")
        assert first["native_correspondence"] and first["rq1_screen"]
        assert len(events)==5 and len(pairs)==1 and pairs[0]["order_verified"]
        assert (pairs[0]["from_name"],pairs[0]["to_name"])==("shell","view")
        assert next(x["category"] for x in events.values() if x["tool_name"]=="skill")=="Retrieval"
        second, events, pairs = extract(legacy,("example/demo",1,3,1),"success",root/"legacy-output")
        assert second["rq1_screen"] and len(events)==2 and len(pairs)==1 and not pairs[0]["order_verified"]
    print("Synthetic extraction checks passed")


if __name__=="__main__":
    main()

