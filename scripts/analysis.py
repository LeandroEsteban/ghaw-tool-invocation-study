"""Compute descriptive estimates without treating invocations as independent samples."""
from collections import Counter, defaultdict
from itertools import product
from statistics import mean, median, stdev

from common import CATEGORIES, check, csv_file, enabled, json_file, read_csv, read_json

STAT_FIELDS = ("n", "mean", "median", "sd", "q1", "q3", "iqr", "min", "max")
FREQ_FIELDS = ("level", "count", "share_pooled", "share_equal_run", "share_equal_repository",
               "runs_present", "runs", "runs_with_denominator", "repositories", "repositories_with_denominator")

def quantile(values, fraction):
    index = (len(values) - 1) * fraction
    whole = int(index)
    return values[whole] + (values[min(whole + 1, len(values) - 1)] - values[whole]) * (index - whole)

def describe(values):
    x = sorted(v for v in values if v is not None)
    if not x:
        return dict(zip(STAT_FIELDS, [0] + [None] * 8))
    lo, hi = quantile(x, .25), quantile(x, .75)
    return dict(zip(STAT_FIELDS, (len(x), mean(x), median(x), stdev(x) if len(x)>1 else None,
                                  lo, hi, hi-lo, x[0], x[-1])))

def group(items, fn):
    out = defaultdict(list)
    for item in items:
        out[fn(item)].append(item)
    return out

def diff(a, b):
    return None if a is None or b is None else a-b

class Corpus:
    def __init__(self, package):
        data = package / "data/processed"
        self.repos = read_csv(data / "repositories.csv")
        self.workflows = read_csv(data / "workflows.csv")
        self.runs = read_csv(data / "runs.csv")
        self.events = group(read_csv(data / "tool_invocations.csv"), lambda r:r["run_key"])
        self.pairs = group(read_csv(data / "tool_transitions.csv"), lambda r:r["run_key"])
        self.excluded = read_csv(data / "excluded_runs.csv")
        self.quality = read_csv(data / "data_quality.csv")
        self.failures = read_csv(data / "failure_classification.csv")
        self.classification = read_csv(data / "tool_classification.csv")
        self.names = {r["tool"]:r.get("tool_name") or r["tool"] for r in self.classification}
        self.archive = read_csv(package / "data/metadata/originals_index.csv")
        self.match = read_csv(package / "data/metadata/rq2_evidence.csv")
        self.provenance = read_json(package / "data/metadata/provenance.json")
        self.metrics = {}
        self.verified = defaultdict(list)
        self.chain = defaultdict(list)
        self.checks = []
        self.rq1 = [r for r in self.runs if enabled(r["rq1"])]
        self.rq2 = [r for r in self.runs if enabled(r["rq2"])]
        self.validate()
        for r in self.runs:
            key = r["run_key"]
            ev, edges = self.events[key], self.verified[key]
            chains = self.chain[key]
            self.metrics[key] = {"run_key": key, "repository": r["repository"], "workflow_key": r["workflow_key"],
                                 "conclusion": r["conclusion"], "profile": r["profile"], "sample_batch":r["sample_batch"],
                                 "rq1": r["rq1"], "rq2": r["rq2"], "rq2_stratum":r["rq2_stratum"],
                                 "invocations": len(ev) if r["observed_calls"] else None,
                                 "distinct_tools":len({x["tool"] for x in ev}) if r["observed_calls"] else None,
                                 "orderable_pairs":len(edges) if edges else None,
                                 "longest_verified_chain":max(map(len, chains)) if chains else None,
                                 "tool_repeat":sum(e["from_tool"]==e["to_tool"] for e in edges)/len(edges) if edges else None,
                                 "category_repeat":sum(e["from_category"]==e["to_category"] for e in edges)/len(edges) if edges else None}

    def tool_name(self, key):
        return self.names[key]

    def assert_check(self, name, condition, evaluated):
        check(condition, name)
        self.checks.append({"test":name, "evaluated":evaluated,"state":"passed"})

    def validate(self):
        repo_keys = {r["repository"] for r in self.repos}
        wf = {r["workflow_key"]:r for r in self.workflows}
        runs = {r["run_key"]:r for r in self.runs}
        b = self.assert_check
        b("exactly_25_unique_repositories",len(repo_keys)==len(self.repos)==25,25)
        b("unique_workflows",len(wf)==len(self.workflows),len(wf))
        b("unique_run_attempts_and_linked_workflows",len(runs)==len(self.runs) and all(
          r["workflow_key"] in wf and r["repository"] in repo_keys and r["repository"]==wf[r["workflow_key"]]["repository"]
          for r in self.runs),len(runs))
        b("exact_repository_coverage_in_rq1",{r["repository"] for r in self.rq1}==repo_keys,len(self.rq1))
        for name, items in (("quality", self.quality), ("originals", self.archive)):
            b(f"{name}_one_row_per_attempt",len(items)==len(runs) and {r["run_key"] for r in items}==set(runs),len(items))
        b("failure_table_one_row_per_failure",len({r["run_key"] for r in self.failures})==len(self.failures) and
          {r["run_key"] for r in self.failures}=={r["run_key"] for r in self.runs if r["conclusion"]=="failure"},len(self.failures))
        exc = {e["run_key"]:e for e in self.excluded}
        b("exclusive_exclusions_and_inclusion_flags",len(exc)==len(self.excluded) and all(
            (k in runs)==enabled(e["acquired"]) and
            (k not in runs or all(enabled(e[f"excluded_{rq}"]) != enabled(runs[k][rq]) for rq in ("rq1","rq2")))
            for k,e in exc.items()) and all((enabled(r["rq1"]) and enabled(r["rq2"])) or r["run_key"] in exc for r in self.runs),len(exc))
        event_ids = set()
        edge_ids = set()
        invocations = 0
        transitions = 0
        b("all_trace_keys_registered",set(self.events)|set(self.pairs)<=set(runs),len(set(self.events)|set(self.pairs)))
        for key,r in runs.items():
            attached = sorted(self.events[key],key=lambda e:int(e["record_order"]))
            raw_edges = self.pairs[key]
            by_id = {e["invocation_id"]:e for e in attached}
            check(len(by_id)==len(attached) and not by_id.keys()&event_ids,"Duplicate invocation ID")
            event_ids.update(by_id)
            check([int(e["record_order"]) for e in attached] == list(range(1,len(attached)+1)), f"Ordinal gap in {key}")
            if r["observed_calls"]:
                check(int(r["observed_calls"])==len(attached),f"Invocation count mismatch in {key}")
            else:
                check(not attached,f"Missing trace falsely interpreted as events in {key}")
            check(all(e["category"] in CATEGORIES and e["trace_sha256"]==r["trace_sha256"] and
                      e["trace_member"]==r["trace_member"] and e["archive_ref"]==r["archive_ref"] and
                      all(e[f]==r[f] for f in ("repository","workflow_id","run_id","run_attempt")) for e in attached),
                      f"Invocation lineage mismatch in {key}")
            if r["observed_pairs"]:
                check(int(r["observed_pairs"])==len(raw_edges),f"Transition count mismatch in {key}")
            for edge in raw_edges:
                a, z = by_id[edge["from_id"]], by_id[edge["to_id"]]
                check(a["segment"]==z["segment"]==edge["segment"] and int(z["record_order"])==int(a["record_order"])+1
                      and a["line"]==edge["from_line"] and z["line"]==edge["to_line"]
                      and a["tool"]==edge["from_tool"] and z["tool"]==edge["to_tool"]
                      and a["category"]==edge["from_category"] and z["category"]==edge["to_category"],
                      f"Transition crosses a segment or skips a recorded invocation in {key}")
                edge_id = (edge["from_id"],edge["to_id"])
                check(edge_id not in edge_ids, "Duplicate transition")
                edge_ids.add(edge_id)
                if enabled(edge["order_verified"]):
                    check(edge["basis"]=="sequential_singleton_batches" and a["batch_size"]==z["batch_size"]=="1"
                          and int(a["line"])<int(a["complete_line"])<int(z["request_line"])<int(z["line"]),
                          f"Unverified sequence in {key}")
                    self.verified[key].append(edge)
            self.events[key] = attached
            self.chain[key] = runs_of_edges(self.verified[key], by_id)
            invocations += len(attached)
            transitions += len(raw_edges)
        b("invocations_unique_and_anchored",invocations==len(event_ids),invocations)
        b("pairs_unique_same_run_attempt_segment_and_consecutive",transitions==len(edge_ids),transitions)
        b("rq1_order_flags_match_edges",all(enabled(r["rq1_order"])==bool(self.verified[r["run_key"]]) for r in self.rq1),len(self.rq1))
        expected = group(self.rq2, lambda r:r["rq2_stratum"])
        b("eligible_rq2_has_both_conclusions_each_stratum",all(
            k and {r["conclusion"] for r in v}=={"success","failure"} and
            len({(r["repository"],r["workflow_id"],r["event"],r["profile"],r["configuration_blob_sha"]) for r in v})==1 and
            all(enabled(r["rq2_candidate"]) and int(r["observed_calls"])>0 and r["configuration_blob_sha"] and
                (r["conclusion"]=="success" or r["failure_boundary"]=="post") for r in v)
            for k,v in expected.items()),len(expected))
        for members in expected.values():
            ordered_conclusions = {r["conclusion"] for r in members if self.verified[r["run_key"]]}
            for r in members:
                check(enabled(r["rq2_order"]) == (len(ordered_conclusions)==2 and bool(self.verified[r["run_key"]])),
                      "RQ2 order flag disagrees with support in both outcomes")
        b("rq2_order_requires_both_outcomes",True,len(expected))
        expected_pairs = {(f["run_key"],s["run_key"]) for v in expected.values() for f,s in product(v, repeat=2)
                          if f["conclusion"]=="failure" and s["conclusion"]=="success"}
        b("rq2_crosswalk_complete_and_unique",expected_pairs=={(x["failure_run_key"],x["success_run_key"]) for x in self.match}
          and len(expected_pairs)==len(self.match),len(self.match))
        tool_category = {r["tool"]:r["category"] for r in self.classification}
        b("tool_classification_unique_and_concordant",len(tool_category)==len(self.classification) and
          all(tool_category.get(e["tool"])==e["category"] for v in self.events.values() for e in v),len(tool_category))

def runs_of_edges(edges, events):
    runs = []
    for edge in sorted(edges,key=lambda e:int(e["from_line"])):
        left, right = edge["from_id"], edge["to_id"]
        if runs and runs[-1][-1]["invocation_id"] == left:
            runs[-1].append(events[right])
        else:
            runs.append([events[left], events[right]])
    return runs

def distribution(rows, bundles, field, axes=None):
    by_run = [(r["repository"], Counter(item[field] for item in bundles[r["run_key"]])) for r in rows]
    bins = defaultdict(list)
    for repo, counts in by_run:
        if counts:
            bins[repo].append((counts,sum(counts.values())))
    total = Counter()
    for _, c in by_run:
        total.update(c)
    n = sum(total.values())
    levels = sorted(total,key=lambda item:(-total[item],item)) if axes is None else axes
    result = []
    for level in levels:
        local = [[c[level]/size for c,size in counts] for counts in bins.values()]
        shares = [value for sub in local for value in sub]
        result.append(dict(zip(FREQ_FIELDS,(level,total[level],total[level]/n if n else None,
                            mean(shares) if shares else None,mean(map(mean,local)) if local else None,
                            sum(c[level]>0 for _,c in by_run),len(rows),len(shares),
                            len({r["repository"] for r in rows}),len(bins)))))
    check(sum(r["count"] for r in result)==n,"Frequency total does not reconcile")
    if n:
        for col in ("share_pooled","share_equal_run","share_equal_repository"):
            check(abs(sum(r[col] for r in result)-1)<1e-9,f"Incorrect frequency denominator in {col}")
    return result

def edges_for(rows, corpus):
    return [x for r in rows for x in corpus.verified[r["run_key"]]]

def matrix(edges, dim, axes):
    counts = Counter((e[f"from_{dim}"],e[f"to_{dim}"]) for e in edges)
    origin = Counter(e[f"from_{dim}"] for e in edges)
    long = [{"from":a,"to":b,"count":counts[a,b],"origin_total":origin[a],
             "p_to_given_from":counts[a,b]/origin[a] if origin[a] else None,
             "global_share":counts[a,b]/len(edges) if edges else None}
            for a,b in product(axes,repeat=2)]
    check(sum(r["count"] for r in long)==len(edges),"Matrix count mismatch")
    check(all(abs(sum(r["p_to_given_from"] for r in long if r["from"]==a)-1)<1e-9 for a in origin),
        "Conditional matrix row does not sum to one")
    return long

def write_matrix(out, name, edges, dim, axes, corpus):
    long = matrix(edges, dim, axes)
    if dim == "tool":
        for row in long:
            row.update(from_name=corpus.tool_name(row["from"]), to_name=corpus.tool_name(row["to"]))
    csv_file(out/f"{name}_long.csv",sorted(long,key=lambda r:(-r["count"],r["from"],r["to"])))
    rows = group(long, lambda r:r["from"])
    for label,field in (("absolute","count"),("row_normalized","p_to_given_from")):
        csv_file(out/f"{name}_{label}.csv",
                 [{"from":a,**{r["to"]:r[field] for r in rows[a]}} for a in axes])

def annotate_stats(rows, corpus, fields):
    return [{"metric":f,**describe(corpus.metrics[r["run_key"]][f] for r in rows)} for f in fields]

MEASURES = ("invocations","distinct_tools","orderable_pairs","longest_verified_chain","tool_repeat","category_repeat")

def metrics(package, out):
    c = Corpus(package)
    res = out/"results"
    root = res/"rq1"
    q2 = res/"rq2"
    raw_invocations = sum(map(len,c.events.values()))
    raw_pairs = sum(map(len,c.pairs.values()))
    listed = len(set(r["run_key"] for r in c.runs+c.excluded))
    denom = c.provenance
    rq1, rq2 = c.rq1, c.rq2
    rq1_seq = [r for r in rq1 if enabled(r["rq1_order"])]
    rq2_seq = [r for r in rq2 if enabled(r["rq2_order"])]
    stats1 = annotate_stats(rq1, c, MEASURES)
    calls = distribution(rq1,c.events,"tool")
    for call in calls:
        call["tool_name"] = c.tool_name(call["level"])
    cats = distribution(rq1,c.events,"category",CATEGORIES)
    csv_file(root/"frequencies/by_tool.csv",calls)
    csv_file(root/"frequencies/by_category.csv",cats)
    csv_file(root/"by_repository/run_metrics.csv",[c.metrics[r["run_key"]] for r in rq1])
    csv_file(root/"by_repository/statistics_global.csv",stats1)
    scoped_stats, scoped_freq, scoped_pairs = [], [], []
    raw_sequences, verified_sequences = [], []
    for r in rq1:
        k = r["run_key"]
        for segment, ev in group(c.events[k],lambda e:e["segment"]).items():
            raw_sequences.append({"run_key":k,"segment":segment,"profile":r["profile"],
                                  "basis":"record_order_diagnostic","invocations":len(ev),
                                  "tool_sequence":" -> ".join(e["tool"] for e in ev),
                                  "tool_names":" -> ".join(c.tool_name(e["tool"]) for e in ev),
                                  "category_sequence":" -> ".join(e["category"] for e in ev)})
        for i, chain in enumerate(c.chain[k],1):
            verified_sequences.append({"run_key":k,"segment":chain[0]["segment"],"chain_index":i,
                                       "invocations":len(chain),"tool_sequence":" -> ".join(e["tool"] for e in chain),
                                       "tool_names":" -> ".join(c.tool_name(e["tool"]) for e in chain),
                                       "category_sequence":" -> ".join(e["category"] for e in chain)})
    csv_file(root/"sequences/record_order.csv",raw_sequences)
    csv_file(root/"sequences/verified_chains.csv",verified_sequences)
    names = Counter((f["tool_sequence"],f["invocations"]) for f in verified_sequences)
    csv_file(root/"sequences/chain_patterns.csv",[{"tool_sequence":pat,"chain_length":size,"chains":n}
         for (pat,size),n in sorted(names.items(),key=lambda item:(-item[1],item[0]))])
    for scope,key in (("repository","repository"),("workflow","workflow_key")):
        for label, rows in sorted(group(rq1,lambda r:r[key]).items()):
            scoped_stats.extend({"scope":scope,"key":label,**r} for r in annotate_stats(rows,c,MEASURES))
            for dimension in ("tool","category"):
                scoped_freq.extend({"scope":scope,"key":label,"dimension":dimension,**r}
                                   for r in distribution(rows,c.events,dimension))
                e = edges_for(rows,c)
                if e:
                    axes = sorted({x[f"{k}_{dimension}"] for x in e for k in ("from","to")})
                    scoped_pairs.extend({"scope":scope,"key":label,"dimension":dimension,**r}
                                        for r in matrix(e,dimension,axes) if r["count"])
    csv_file(root/"by_repository/statistics_scoped.csv",scoped_stats)
    csv_file(root/"by_repository/frequencies_scoped.csv",scoped_freq)
    csv_file(root/"by_repository/transitions_scoped.csv",scoped_pairs)
    axes = sorted({r["level"] for r in calls})
    for dim, labels in (("tool",axes),("category",CATEGORIES)):
        write_matrix(root/"transitions",dim,edges_for(rq1_seq,c),dim,labels,c)
        edge_bundles = {r["run_key"]: [{"pair":(e[f"from_{dim}"],e[f"to_{dim}"])}
                        for e in c.verified[r["run_key"]]] for r in rq1_seq}
        shares = distribution(rq1_seq,edge_bundles,"pair")
        weighted = []
        for row in shares:
            left,right = row.pop("level")
            weighted.append({"from":left,"to":right,**row})
        csv_file(root/f"transitions/{dim}_weighted_pairs.csv",weighted)
    sensitivity = []
    for tag, rows in (
        ("stage3_primary_only",[r for r in rq1 if r["sample_batch"]=="primary"]),
        ("stage3_all",[r for r in rq1 if r["source_store"]=="etapa3"]),
        ("extension_anchors",[r for r in rq1 if r["source_store"]=="ampliacion"]),
        ("structured_only",[r for r in rq1 if r["profile"]=="copilot-session-paired-v1"]),
        ("legacy_only",[r for r in rq1 if r["profile"]=="copilot-stdio-v1"]),
        *((f"omit:{repo['repository']}",[r for r in rq1 if r["repository"]!=repo["repository"]]) for repo in c.repos)):
        sensitivity.extend({"sample":tag,**r} for r in distribution(rows,c.events,"category",CATEGORIES))
    csv_file(root/"frequencies/sensitivity.csv",sensitivity)

    # Each RQ2 run appears once in its group even when the matching ledger contains multiple links.
    rq2_tools = sorted({e["tool"] for r in rq2 for e in c.events[r["run_key"]]})
    grouped = group(rq2,lambda r:r["conclusion"])
    ordered = group(rq2_seq,lambda r:r["conclusion"])
    group_stats, compartment, q2_stratum_stats, strata_diffs, category_diffs = {}, {}, [], [], []
    stratum_tools, stratum_transitions = [], []
    for status in ("success","failure"):
        rows, sequential = grouped[status], ordered[status]
        stats = annotate_stats(rows,c,MEASURES[:2]) + annotate_stats(sequential,c,MEASURES[2:])
        group_stats[status] = stats
        csv_file(q2/status/"run_metrics.csv",[c.metrics[r["run_key"]] for r in rows])
        csv_file(q2/status/"descriptive_statistics.csv",stats)
        for dim, labels in (("tool",rq2_tools),("category",CATEGORIES)):
            values = distribution(rows,c.events,dim,labels)
            compartment[(status,dim)] = values
            csv_file(q2/status/f"frequencies_{dim}.csv",values)
            write_matrix(q2/"transitions"/status,dim,edges_for(sequential,c),dim,labels,c)
        chains = Counter(" -> ".join(e["tool"] for e in chain)
                         for run in sequential for chain in c.chain[run["run_key"]])
        csv_file(q2/status/"verified_chain_patterns.csv",
                 [{"tool_sequence":chain,"chains":n} for chain,n in chains.most_common()],
                 ("tool_sequence","chains"))
    differences = []
    for dim in ("tool","category"):
        for s,f in zip(compartment[("success",dim)],compartment[("failure",dim)]):
            check(s["level"]==f["level"],"RQ2 frequency levels are misaligned")
            differences.append({"dimension":dim,"level":s["level"],"success_count":s["count"],"failure_count":f["count"],
               "success_share_pooled":s["share_pooled"],"failure_share_pooled":f["share_pooled"],
               "delta_failure_minus_success_pp":100*diff(f["share_pooled"],s["share_pooled"]),
               "delta_equal_run_pp":100*diff(f["share_equal_run"],s["share_equal_run"]),
               "delta_equal_repository_pp":100*diff(f["share_equal_repository"],s["share_equal_repository"])})
    csv_file(q2/"comparisons/group_frequency_differences.csv",differences)
    strata = group(rq2,lambda r:r["rq2_stratum"])
    for key, members in sorted(strata.items()):
        val = group(members,lambda r:r["conclusion"])
        s,f = val["success"],val["failure"]
        st_id = {"rq2_stratum":key,"repository":members[0]["repository"],"workflow_key":members[0]["workflow_key"],
                 "event":members[0]["event"],"configuration_blob_sha":members[0]["configuration_blob_sha"]}
        once = {}
        for status, rows in (("success",s),("failure",f)):
            ordered_members = [r for r in rows if enabled(r["rq2_order"])]
            stats = annotate_stats(rows,c,MEASURES[:2]) + annotate_stats(ordered_members,c,MEASURES[2:])
            once[status] = stats
            q2_stratum_stats.extend({**st_id,"conclusion":status,**x} for x in stats)
        for aa,bb in zip(once["success"],once["failure"]):
            strata_diffs.append({**st_id,"metric":aa["metric"],"success_n":aa["n"],"failure_n":bb["n"],
                                 "success_median":aa["median"],"failure_median":bb["median"],
                                 "delta_failure_minus_success":diff(bb["median"],aa["median"])})
        for a,b in zip(distribution(s,c.events,"category",CATEGORIES),distribution(f,c.events,"category",CATEGORIES)):
            category_diffs.append({**st_id,"category":a["level"],"success_share_equal_run":a["share_equal_run"],
                                   "failure_share_equal_run":b["share_equal_run"],
                                   "delta_failure_minus_success_pp":100*diff(b["share_equal_run"],a["share_equal_run"])})
        tool_axes = sorted({e["tool"] for r in members for e in c.events[r["run_key"]]})
        for a,b in zip(distribution(s,c.events,"tool",tool_axes),distribution(f,c.events,"tool",tool_axes)):
            stratum_tools.append({**st_id,"tool":a["level"],"success_count":a["count"],"failure_count":b["count"],
                                 "success_share_equal_run":a["share_equal_run"],"failure_share_equal_run":b["share_equal_run"],
                                 "delta_failure_minus_success_pp":100*diff(b["share_equal_run"],a["share_equal_run"])})
        s_edges,f_edges = [edges_for([r for r in v if enabled(r["rq2_order"])],c) for v in (s,f)]
        if s_edges and f_edges:
            for dim,labels in (("tool",tool_axes),("category",CATEGORIES)):
                for a,b in zip(matrix(s_edges,dim,labels),matrix(f_edges,dim,labels)):
                    if not (a["count"] or b["count"]):
                        continue
                    delta = diff(b["p_to_given_from"],a["p_to_given_from"])
                    stratum_transitions.append({**st_id,"dimension":dim,"from":a["from"],"to":a["to"],
                         "success_count":a["count"],"failure_count":b["count"],"success_origin_total":a["origin_total"],
                         "failure_origin_total":b["origin_total"],"delta_row_probability_pp":None if delta is None else 100*delta})
    csv_file(q2/"comparisons/within_stratum_statistics.csv",q2_stratum_stats)
    csv_file(q2/"comparisons/within_stratum_differences.csv",strata_diffs)
    csv_file(q2/"comparisons/within_stratum_categories.csv",category_diffs)
    csv_file(q2/"comparisons/within_stratum_tools.csv",stratum_tools)
    csv_file(q2/"comparisons/within_stratum_transitions.csv",stratum_transitions)
    csv_file(q2/"comparisons/within_stratum_effect_summary.csv",[
        {"metric":k,**describe(r["delta_failure_minus_success"] for r in v)}
        for k,v in sorted(group(strata_diffs,lambda r:r["metric"]).items())])
    for dim, labels in (("tool",rq2_tools),("category",CATEGORIES)):
        sch,fch = (matrix(edges_for(ordered[g],c),dim,labels) for g in ("success","failure"))
        rows = []
        for s,f in zip(sch,fch):
            delta = diff(f["p_to_given_from"],s["p_to_given_from"])
            rows.append({"from":s["from"],"to":s["to"],"success_count":s["count"],"failure_count":f["count"],
                         "success_origin_total":s["origin_total"],"failure_origin_total":f["origin_total"],
                         "delta_row_probability_pp":None if delta is None else 100*delta})
        csv_file(q2/"transitions"/f"{dim}_delta.csv",rows)
    annotate_tool_outputs(c, root, q2)
    failures = sorted(Counter((r["failure_boundary"],r["failure_causes"] or "unknown") for r in c.failures).items())
    csv_file(q2/"failure_analysis/by_stage_and_type.csv",
             [{"stage":k[0],"cause_combination":k[1],"runs":n} for k,n in failures])
    stages = Counter(r["failure_boundary"] for r in c.failures)
    statuses = Counter(r["conclusion"] for r in c.runs)
    acquired_groups = Counter(r["outcome_group"] for r in c.runs)
    csv_file(res/"general/conclusions.csv",[{"conclusion":k,"attempts":v} for k,v in sorted(statuses.items())])
    csv_file(res/"general/coverage_groups.csv",[{"group":k,"attempts":v} for k,v in sorted(acquired_groups.items())])
    by_repo = []
    for r in c.repos:
        x=Counter(v["conclusion"] for v in c.runs if v["repository"]==r["repository"])
        by_repo.append({**r,"technical_success":x["success"],"technical_failure":x["failure"],
                        "other_conclusions":sum(v for k,v in x.items() if k not in ("success","failure"))})
    csv_file(res/"general/repository_coverage.csv",by_repo)
    check(sum(int(r["listed_attempts"]) for r in c.repos)==listed,"Listed sum differs from selected scope")
    check(sum(int(r["acquisition_attempted"]) for r in c.repos)==len(c.runs),"Acquisition count differs across scopes")
    c.checks.extend({"test":name,"evaluated":n,"state":"passed"} for name,n in [
        ("all_frequency_estimands_sum_to_one",len(scoped_freq)+len(calls)+len(cats)),
        ("matrix_counts_and_normalized_nonzero_rows_reconcile",len(scoped_pairs)),
        ("repository_inventory_denominators_reconcile",len(c.repos))])
    summary = {
        "general":{"repos":len(c.repos),"workflows_inventoried":len(c.workflows),
          "workflows_with_listed_runs":sum(int(r["listed_count"] or 0)>0 for r in c.workflows),
          "workflows_acquired":len({r["workflow_key"] for r in c.runs}),"listed":listed,"acquired":len(c.runs),
          "saved":sum(r["artifact_state"]=="saved" for r in c.runs),"conclusions":dict(statuses),
          "coverage_groups":dict(acquired_groups),"failure_stages":dict(stages),"raw_invocations":raw_invocations,
          "raw_pairs":raw_pairs,"list_at_api_limit":sum(enabled(r["listing_reached_1000"]) for r in c.workflows)},
        "rq1":{"runs":len(rq1),"repositories":len({r["repository"] for r in rq1}),
          "workflows":len({r["workflow_key"] for r in rq1}),"invocations":sum(r["count"] for r in calls),
          "tools":len(calls),"pairs":len(edges_for(rq1_seq,c)),"sequence_runs":len(rq1_seq),
          "sequence_repositories":len({r["repository"] for r in rq1_seq}),
          "sequence_workflows":len({r["workflow_key"] for r in rq1_seq}),"statistics":stats1,
          "top_tools":calls[:10],"categories":cats},
        "rq2":{"success":len(grouped["success"]),"failure":len(grouped["failure"]),"strata":len(strata),
          "repositories":len({r["repository"] for r in rq2}),
          "sequence_success":len(ordered["success"]),"sequence_failure":len(ordered["failure"]),
          "sequence_strata":len({r["rq2_stratum"] for r in rq2_seq}),
          "pairs_success":len(edges_for(ordered["success"],c)),"pairs_failure":len(edges_for(ordered["failure"],c)),
          "statistics":group_stats,"new_strata_vs_scout":len(strata)-denom["scout_reference_rq2"]["strata"]},
        "provenance":denom,
        "inference":{"tests":False,"confidence_intervals":False,
                     "reason":"targeted scouting, one failure per stratum and clustered observations",
                     "human_independent_review":"pending"}}
    json_file(res/"general/summary.json",summary)
    return c, summary



def annotate_tool_outputs(c, rq1, rq2):
    """Keep stable machine keys and add display names to analytical ledgers."""
    files = (
        (rq1 / "by_repository/frequencies_scoped.csv", "level", "dimension"),
        (rq1 / "by_repository/transitions_scoped.csv", "pair", "dimension"),
        (rq1 / "sequences/chain_patterns.csv", "tool_sequence", ""),
        (rq1 / "transitions/tool_weighted_pairs.csv", "pair", ""),
        (rq2 / "comparisons/group_frequency_differences.csv", "level", "dimension"),
        (rq2 / "comparisons/within_stratum_tools.csv", "tool", ""),
        (rq2 / "comparisons/within_stratum_transitions.csv", "pair", "dimension"),
        (rq2 / "transitions/tool_delta.csv", "pair", ""),
        *((rq2 / outcome / file, key, "") for outcome in ("success", "failure")
          for file, key in (("frequencies_tool.csv", "level"),
                            ("verified_chain_patterns.csv", "tool_sequence"))),
    )
    for path, key, dimension in files:
        rows = read_csv(path)
        for row in rows:
            is_tool = not dimension or row[dimension] == "tool"
            if key == "pair":
                for side in ("from", "to"):
                    row[f"{side}_name"] = c.tool_name(row[side]) if is_tool else ""
            elif key == "tool_sequence":
                row["tool_names"] = " -> ".join(c.tool_name(t) for t in row[key].split(" -> "))
            else:
                row["tool_name"] = c.tool_name(row[key]) if is_tool else ""
        if rows:
            csv_file(path, rows)
