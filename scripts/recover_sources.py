"""Recover tool identities and verified request order from preserved traces."""
import argparse
import json
import re
import hashlib
import shlex
from collections import Counter, defaultdict
from datetime import datetime
from itertools import combinations, pairwise
from pathlib import Path
from zipfile import ZipFile

from common import PACKAGE, csv_file, enabled, identifier, read_csv, sha256, check

ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
MCP = re.compile(r'^[●✗] ([A-Za-z0-9_.-]{1,80}) \(MCP:\s*([A-Za-z0-9_.-]{1,80})\)$')
SHELL = re.compile(r'^[●✗] .+? \(shell\)$')
SLUG = re.compile(r'[a-zA-Z0-9_.-]{1,70}\Z')
SENSITIVE = re.compile(r'(?i)(?:github_pat_|gh[pousr]_|[a-f0-9]{25,}|bearer|password|private.key|auth.token)')
KNOWN_SHELL = {"bash","powershell","shell"}
COLUMNS = ("tool","category_original","definition_provider","interface","original_name","rq1_calls","rq2_calls",
           "total_calls","matched_calls","identity_evidence","example_run_key","example_member","example_line",
           "schema_example_run_key","schema_example_member","schema_sha256","schema_variants","schema_matches")

def name_key(data, field):
    p, t = data.get("mcpServerName"), data.get("mcpToolName")
    if isinstance(p,str) and p and isinstance(t,str) and t:
        return f"{p.lower()}/mcp/{t.lower()}"
    n = data.get(field)
    if not p and isinstance(n,str) and n:
        return f"local/native/{n.lower()}"
    return ""

def timestamp(t):
    if isinstance(t,str) and t.endswith("Z"):
        try:
            return datetime.fromisoformat(t.replace("Z","+00:00"))
        except ValueError:
            pass
    return None

def json_lines(raw):
    return {i:json.loads(line) for i,line in enumerate(raw.decode("utf-8-sig").splitlines(),1) if line.strip()}

def recorded_calls(records):
    starts, stops = defaultdict(list), defaultdict(list)
    requests = defaultdict(list)
    segment = 1
    for pos, event in records.items():
        typ,d = event["type"],event["data"]
        if typ=="session.resume":
            segment+=1
        if typ=="assistant.message":
            for t in d.get("toolRequests") or []:
                requests[t.get("toolCallId")].append((pos,segment,t,event.get("timestamp")))
        if typ in ("tool.execution_start","tool.execution_complete"):
            (starts if typ.endswith("_start") else stops)[d.get("toolCallId")].append((pos,segment,d,event.get("timestamp")))
    return requests,starts,stops

def basename(path):
    return path.replace("\\","/").rsplit("/",1)[-1]

def pure_check(cmd):
    """Identify a narrow, conservative subset of single deterministic shell commands."""
    if not isinstance(cmd,str) or not cmd.strip() or re.search(r'[;&|<>$\x60\\\n\r(){}*?]',cmd):
        return "", ""
    try:
        parts=shlex.split(cmd,posix=True)
    except ValueError:
        return "", ""
    if not parts or not re.fullmatch(r'[a-z][a-z0-9]*',parts[0]):
        return "", ""
    allowed = {
      "cat":("Retrieval",("n","b","s")), "head":("Retrieval",("n","c","q")),
      "tail":("Retrieval",("n","c","q")), "pwd":("Retrieval",("P","L")),
      "ls":("Retrieval",("a","l","A","1","h","d","t","r","R")),
      "grep":("Retrieval",("n","i","r","R","E","F","v","l","c","w","q")),
      "rg":("Retrieval",("n","i","S","F","v","l","c","w","q","H","N")),
      "stat":("Retrieval",()), "wc":("Processing/Execution",("l","w","c","m","L")),
      "sort":("Processing/Execution",("n","r","u","f","b")), "uniq":("Processing/Execution",("c","d","u")),
      "mkdir":("Modification",("p","v")), "touch":("Modification",()),
      "cp":("Modification",("a","r","R","p")), "mv":("Modification",("f","v")),
      "rm":("Modification",("f","r","R","v")),
    }
    found=allowed.get(parts[0])
    if not found:
        return "", ""
    for arg in parts[1:]:
        if arg.startswith("-") and arg not in ("-","--") and (arg.startswith("--") or any(x not in found[1] for x in arg[1:])):
            return "", ""
    return found[0],parts[0]

def schema_records(z, members, needed):
    for f in members:
        if basename(f)!="tools.json" or z.getinfo(f).file_size>2_000_000:
            continue
        raw=z.read(f)
        try:
            obj=json.loads(raw)
        except ValueError:
            continue
        if not isinstance(obj,dict):
            continue
        servers=obj.get("servers",{})
        if not isinstance(servers,dict):
            continue
        for provider, server in servers.items():
            tools=server.get("tools",[]) if isinstance(server,dict) else server if isinstance(server,list) else []
            for t in tools:
                if not isinstance(t,dict):
                    continue
                n=t.get("name","")
                if n and f"{provider.lower()}/mcp/{n.lower()}" in needed and isinstance(t.get("description"),str):
                    yield f"{provider.lower()}/mcp/{n.lower()}", f, hashlib.sha256(raw).hexdigest(), identifier(t["description"]), t["description"]

def rpc_schema_records(z,members,needed):
    # An input schema counts only in a list response linked to an explicit tools/list request.
    for f in members:
        if basename(f)!="rpc-messages.jsonl" or z.getinfo(f).file_size>12_000_000:
            continue
        parsed=[]
        with z.open(f) as source:
            for pos,line in enumerate(source,1):
                if b'tools/list' not in line and (b'"inputSchema"' not in line or b'"tools"' not in line):
                    continue
                try:
                    row=json.loads(line)
                except ValueError:
                    continue
                msg=row.get("payload",{})
                if isinstance(msg,dict):
                    parsed.append((pos,row,msg))
        calls={(x.get("server_id"),msg.get("id")) for _,x,msg in parsed if msg.get("method")=="tools/list" and isinstance(msg.get("id"),(int,str))}
        for pos,row,msg in parsed:
            prov,msg_id=row.get("server_id"),msg.get("id")
            if (prov,msg_id) not in calls or not isinstance(prov,str) or not isinstance(msg.get("result"),dict):
                continue
            for tool in msg["result"].get("tools") or []:
                if not isinstance(tool,dict):
                    continue
                key=f'{prov.lower()}/mcp/{str(tool.get("name","")).lower()}'
                if key in needed and isinstance(tool.get("inputSchema"),dict):
                    # Only the schema digest is public. Property names and examples may be sensitive.
                    yield key,f,pos,identifier(json.dumps(tool["inputSchema"],sort_keys=True,ensure_ascii=False))

def infrastructure_counts(z, members):
    result = Counter()
    for member in members:
        name = basename(member)
        if name not in ("rpc-messages.jsonl", "mcp-gateway.log"):
            continue
        with z.open(member) as stream:
            for line in stream:
                if name=="mcp-gateway.log":
                    result["gateway_tools_call_lines"]+=b"tools/call" in line
                    result["gateway_tools_list_lines"]+=b"tools/list" in line
                    continue
                if b"tools/call" not in line and b"tools/list" not in line:
                    continue
                try:
                    record=json.loads(line)
                except ValueError:
                    continue
                payload=record.get("payload")
                if isinstance(payload,dict):
                    method=payload.get("method")
                    if method in ("tools/call","tools/list"):
                        result["rpc_" + method.replace("/","_")] += 1
                        if isinstance(payload.get("id"),(int,str)):
                            result["rpc_" + method.replace("/","_") + "_with_id"] += 1
    return {key:result[key] for key in ("gateway_tools_call_lines","gateway_tools_list_lines",
            "rpc_tools_call","rpc_tools_list","rpc_tools_call_with_id","rpc_tools_list_with_id")}


def recover(package, stage3, extension):
    roots={"etapa3":stage3,"ampliacion":extension}
    runs=read_csv(package/"data/processed/runs.csv")
    evs=defaultdict(list)
    for e in read_csv(package/"data/processed/tool_invocations.csv"):
        evs[e["run_key"]].append(e)
    edges=defaultdict(list)
    for e in read_csv(package/"data/processed/tool_transitions.csv"):
        if enabled(e["order_verified"]):
            edges[e["run_key"]].append(e)
    classifications={r["tool"]:r.get("category_original") or r["category"] for r in read_csv(package/"data/processed/tool_classification.csv")}
    identities, example, schemas, rpc_found = defaultdict(Counter), {}, defaultdict(set), {}
    schema_examples = {}
    cq, cr, counts = Counter(), Counter(), Counter()
    audit_rows, batches_rows, relations, inside, purposes = [], [], [], [], []
    metadata, artifacts = [], []
    definitive_ids=set()
    hash_seen=set()
    for run in runs:
        rk=run["run_key"]
        q1,q2=enabled(run["rq1"]),enabled(run["rq2"])
        if not run["archive_ref"]:
            check(not evs[rk],f"Invocations without source at {rk}")
            continue
        path=roots[run["source_store"]]/run["archive_ref"]
        check(sha256(path)==run["artifact_sha256"],f"Archive checksum mismatch for {rk}")
        check(run["artifact_sha256"] not in hash_seen,"Duplicate archive hash in scope")
        hash_seen.add(run["artifact_sha256"])
        counts["original_zips_verified"]+=1
        with ZipFile(path) as z:
            members=[f for f in z.namelist() if not f.endswith("/")]
            groups=Counter(basename(f) for f in members)
            artifacts.append({"run_key":rk,"archive_ref":run["archive_ref"],"store":run["source_store"],
                              "stdio":groups["agent-stdio.log"],"projection":groups["agent-session.jsonl"],
                              "native":groups["events.jsonl"],"rpc":groups["rpc-messages.jsonl"],"gateway":groups["mcp-gateway.log"],
                              "tool_catalog":groups["tools.json"],"workflow_lock_candidates":sum(f.endswith((".lock.yml",".lock.yaml")) for f in members),
                              "aw_metadata":groups["aw_info.json"],"firewall_config":groups["awf-config.json"],
                              **infrastructure_counts(z,members)})
            if not run["trace_member"] or not evs[rk]:
                continue
            raw=z.read(run["trace_member"])
            check(hashlib.sha256(raw).hexdigest()==run["trace_sha256"],f"Trace checksum mismatch for {rk}")
            v=Counter()
            structured=run["profile"]=="copilot-session-paired-v1"
            projected, proj = {}, None
            nt_rec=None
            if structured:
                projected=json_lines(raw)
                proj=recorded_calls(projected)
                if run["native_member"] and run["native_sha256"]:
                    native_raw=z.read(run["native_member"])
                    check(hashlib.sha256(native_raw).hexdigest()==run["native_sha256"],f"Native hash differs for {rk}")
                    native=json_lines(native_raw)
                    nt_rec=recorded_calls(native)
                init=next((e["data"] for e in projected.values() if e["type"]=="session.init"),{})
                md={key:str(init[key]) for key in ("sourceEngine","copilotVersion","version") if
                    key in init and SLUG.fullmatch(str(init[key])) and not SENSITIVE.search(str(init[key]))}
                metadata.append({"run_key":rk,"profile":run["profile"],"source_engine":md.get("sourceEngine",""),
                                 "engine_version":md.get("copilotVersion",""),"session_schema_version":md.get("version",""),
                                 **aw_versions(z,members)})
                v["restarts"]=sum(e["type"]=="session.resume" for e in projected.values())
                if q1:
                    check(nt_rec is not None and all(set(p)==set(n) for p,n in zip(proj,nt_rec)),"Native request/start/finish ID sets differ")
                    check(len(proj[0])==len(proj[1])==len(proj[2])==len(evs[rk]),"Unexpected structural event dropped")
            else:
                lines=raw.decode("utf-8-sig").splitlines()
                if q1:
                    recognized = []
                    for pos, original in enumerate(lines,1):
                        header = ANSI.sub("",original).split(" · ",1)[0]
                        if MCP.fullmatch(header) or SHELL.fullmatch(header):
                            recognized.append(pos)
                    check(recognized == [int(e["line"]) for e in evs[rk]],"Legacy recognizable headers differ from exported lines")
                v["legacy_attempt_markers"]=sum(bool(re.match(r'^\[copilot-harness\]\s+attempt\s+[0-9]+:',l)) for l in lines)
            needed=set()
            batch_index=defaultdict(list)
            native_times={}
            for e in evs[rk]:
                tool=e["tool"]
                cq[tool]+=q1
                cr[tool]+=q2
                counts["invocations_audited"]+=1
                v["observed"]+=1
                v[f"outcome_{e['invocation_outcome']}"]+=1
                idx=int(e["line"])
                if structured:
                    actual=projected[idx]
                    d=actual["data"]
                    cid=d["toolCallId"]
                    start=proj[1][cid]
                    request=proj[0][cid]
                    completion=proj[2].get(cid,[])
                    check(actual["type"]=="tool.execution_start" and any(p[0]==idx for p in start),"Unexpected start locator")
                    target=[x for x in request if x[0]==int(e["request_line"])]
                    check(len(target)==1,"Request locator lacks unique call")
                    req=target[0]
                    key=name_key(d,"toolName")
                    check(key and key==name_key(req[2],"name"),"Request and event identity differ")
                    check(identifier(run["repository"],run["workflow_id"],run["run_id"],run["run_attempt"],cid)==e["invocation_id"],
                          "Run-specific event hash differs")
                    if e["complete_line"]:
                        comp_pos=int(e["complete_line"])
                        check(any(x[0]==comp_pos and x[2].get("success")== (e["invocation_outcome"]=="success") for x in completion),
                              "Completion and outcome disagree")
                    if q1:
                        check(all(len(x)==1 for x in (request,start,completion)),"Duplicate event within analytical source")
                        check(all(len(x.get(cid,()))==1 for x in nt_rec),"Native event ID not unique")
                        nq,ns,ne=(a[cid][0] for a in nt_rec)
                        check(name_key(nq[2],"name")==name_key(ns[2],"toolName")==key and
                              ne[2].get("success")==completion[0][2].get("success"),"Native signature differs")
                        native_times[e["invocation_id"]]=(timestamp(nq[3]),timestamp(ns[3]),timestamp(ne[3]))
                        batch_index[(int(e["segment"]),int(e["request_line"]))].append(
                           (e, timestamp(req[3]),timestamp(actual.get("timestamp")), timestamp(completion[0][3])))
                        v["both_timestamp_complete"]+=all(t is not None for t in native_times[e["invocation_id"]]) and all(
                            t is not None for t in batch_index[(int(e["segment"]),int(e["request_line"]))][-1][1:])
                        if tool=="local/execution/shell":
                            args=req[2].get("arguments")
                            command=args.get("command") if isinstance(args,dict) else None
                            category,executable=pure_check(command)
                            if category:
                                purposes.append({"invocation_id":e["invocation_id"],"run_key":rk,"purpose_category":category,
                                                 "executable_family":executable,"status":"restricted_command_rule"})
                            v["shell_command_present"]+=isinstance(command,str)
                else:
                    line=ANSI.sub("",lines[idx-1]).split(" · ",1)[0]
                    m=MCP.fullmatch(line)
                    check(bool(m or SHELL.fullmatch(line)),"Legacy marker not found")
                    check(identifier(run["repository"],run["workflow_id"],run["run_id"],run["run_attempt"],"stdio",idx)==e["invocation_id"],
                          "Legacy event hash differs")
                    key=f"{m[2].lower()}/mcp/{m[1].lower()}" if m else "local/execution/shell"
                if tool.startswith("unknown/"):
                    check(tool=="unknown/"+hashlib.sha256(key.encode()).hexdigest(),"Mask fails round-trip")
                elif tool!="local/execution/shell":
                    check(tool==key,"Canonical named tool differs")
                else:
                    check(key=="local/execution/shell" or key.rsplit("/",1)[-1] in KNOWN_SHELL,"Unexpected shell alias")
                canonical=tool if tool=="local/execution/shell" else key
                if key.count("/")!=2 or any(not SLUG.fullmatch(piece) or SENSITIVE.search(piece) for piece in key.split("/")):
                    canonical=""
                identities[tool][canonical]+=1
                check(e["invocation_id"] not in definitive_ids,"Duplicate exported invocation ID")
                definitive_ids.add(e["invocation_id"])
                if tool not in example:
                    example[tool]=(rk,run["trace_member"],idx)
                if canonical:
                    needed.add(canonical)
            for key, member, blob, desc_hash, _ in schema_records(z,members,needed):
                schemas[key].add(desc_hash)
                if key not in schema_examples:
                    schema_examples[key]=(rk,member,blob)
            for key,member,pos,digest in rpc_schema_records(z,members,needed):
                rpc_found.setdefault(key,(rk,member,pos,digest))
            if q1 and structured:
                export_order(rk,batch_index,native_times,edges[rk],batches_rows,relations,inside,v)
            audit_rows.append({"run_key":rk,"profile":run["profile"],"rq1":q1,"rq2":q2,"outcome":run["conclusion"],
                               **{k:v[k] for k in ("observed","outcome_success","outcome_failure","outcome_unknown",
                               "outcome_reported_rejection","restarts","legacy_attempt_markers","both_timestamp_complete",
                               "shell_command_present","batch_count","multi_batches","adjacent_batches",
                               "strict_timestamp_support","strict_timestamp_not_supported","between_batch_boundaries",
                               "within_batch_temporal_links")}})
    out=[]
    for tool,items in sorted(identities.items()):
        check(len(items)==1,"An identity has multiple canonical preimages")
        k,n=next(iter(items.items()))
        provider,interface,name=k.split("/") if k else ("","","")
        rk,member,line=example[tool]
        s= schema_examples.get(k,("","",""))
        rr=rpc_found.get(k,("","","",""))
        out.append(dict(zip(COLUMNS,(tool,classifications[tool],provider,interface,name,cq[tool],cr[tool],n,n,runs_evidence(tool),
                      rk,member,line,*s,len(schemas[k]),int(bool(s[0]))))) |
                   dict(zip(("rpc_schema_run_key","rpc_schema_member","rpc_schema_line","rpc_schema_sha256"),rr)))
    data=package/"data/metadata"
    csv_file(data/"identity_recovery.csv",out)
    csv_file(data/"trace_version_inventory.csv",metadata)
    csv_file(data/"artifact_member_inventory.csv",artifacts)
    csv_file(data/"shell_purpose_restricted.csv",purposes)
    for name,rows in (("request_batches",batches_rows),("ordered_batch_boundaries",relations),
                      ("temporal_links_within_batch",inside)):
        fields = ("run_key","batch_id","before_id","after_id","source") if name=="temporal_links_within_batch" else None
        csv_file(data/f"{name}.csv",rows,fields)
    count_rq1=Counter()
    for a in audit_rows:
        if a["rq1"]:
            count_rq1.update({key:int(n) for key,n in a.items() if type(n) is int})
    print("Recovered",len(out),"tool identities from",counts["invocations_audited"],"invocations")
    print("Verified",counts["original_zips_verified"],"archive hashes and",
          count_rq1["strict_timestamp_support"],"RQ1 transitions by timestamp")


def aw_versions(z,members):
    fields = {"agent_version": "aw_info_agent_version", "awf_version": "awf_version",
              "cli_version": "gh_aw_cli_version"}
    versions = dict.fromkeys(fields.values(), "")
    for f in members:
        if basename(f)!="aw_info.json" or z.getinfo(f).file_size>50000:
            continue
        try:
            value=json.loads(z.read(f))
        except ValueError:
            continue
        if isinstance(value,dict):
            for k, column in fields.items():
                v=value.get(k)
                if isinstance(v,str) and re.fullmatch(r'v?\d+\.\d+\.\d+(?:[-.][a-zA-Z0-9._-]{1,15})?',v):
                    versions[column] = v
    return versions

def runs_evidence(tool):
    return "sha256_recomputed_from_original_name" if tool.startswith("unknown/") else "original_event_or_header"

def export_order(rk,batches,native,main,batch_rows,relations,inside,counts):
    index={}
    for (segment,line), entries in sorted(batches.items()):
        counts["batch_count"]+=1
        counts["multi_batches"]+=len(entries)>1
        group=f"{rk}:{segment}:{line}"
        batch_rows.append({"run_key":rk,"segment":segment,"request_line":line,"batch_id":group,
                           "n_calls":len(entries),"tool_ids":"|".join(sorted(e["tool"] for e,*_ in entries)),
                           "invocation_ids":"|".join(sorted(e["invocation_id"] for e,*_ in entries))})
        for e,req,start,end in entries:
            index[e["invocation_id"]]=(req,start,end)
        for a,b in combinations(entries,2):
            for first,second in ((a,b),(b,a)):
                x,_,_,done=first
                y,_,start,_=second
                xn=native[x["invocation_id"]][2]
                yn=native[y["invocation_id"]][1]
                if done and start and xn and yn and done<start and xn<yn:
                    inside.append({"run_key":rk,"batch_id":group,"before_id":x["invocation_id"],"after_id":y["invocation_id"],
                                   "source":"both_timestamps_finish_before_start"})
                    counts["within_batch_temporal_links"]+=1
    for ((s,l),a),((t,m),b) in pairwise(sorted(batches.items())):
        if s!=t: continue
        counts["adjacent_batches"]+=1
        s_done=[e[3] for e in a]; n_done=[native[e[0]["invocation_id"]][2] for e in a]
        br=b[0][1]; bn=native[b[0][0]["invocation_id"]][0]
        if br and bn and all(x is not None and x<br for x in s_done) and all(x is not None and x<bn for x in n_done):
            relations.append({"run_key":rk,"segment":s,"from_request_line":l,"to_request_line":m,
                              "from_n":len(a),"to_n":len(b),"involves_multi":len(a)>1 or len(b)>1,
                              "basis":"both_timestamps_all_finish_before_next_request"})
            counts["between_batch_boundaries"]+=1
    for edge in main:
        a,b=edge["from_id"],edge["to_id"]
        ap,bp=index[a][2],index[b][0]
        an,bn=native[a][2],native[b][0]
        k="strict_timestamp_support" if ap and bp and an and bn and ap<bp and an<bn else "strict_timestamp_not_supported"
        counts[k]+=1

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package",type=Path,default=PACKAGE)
    parser.add_argument("--stage3",type=Path,required=True)
    parser.add_argument("--extension",type=Path,required=True)
    args=parser.parse_args()
    recover(args.package,args.stage3,args.extension)

