"""只评主体和真实调用边界，原题与回答不进入结果文件。"""
from collections import Counter
import re
from app.query_process.query_planning import split_covers_pair
from app.query_process.citation_check import indices
from .phase30_holdout import ARMS,COUNTS


def series_covered(labels,queries):
    def seen(text):
        return {s for s in labels if re.search(r"(?<![a-z0-9])"+re.escape(s)+r"(?![a-z0-9])",text,re.I)}
    targets=[seen(q) for q in queries]
    return bool(targets and all(len(t)==1 for t in targets) and set.union(*targets)==set(labels))


def grade(case,result,calls,cards):
    expected=set(case["items"])
    kind=case["kind"]
    chosen=set(result.get("item_names") or [])
    docs=result.get("context_chunks") or []
    citations=result.get("answer_citations") or []
    refs=indices(result.get("answer",""))
    bad_refs=any(not 1<=i<=len(docs or citations) for i in refs)
    seen={d.get("item_name") for d in docs}
    scopes=[set(scope) for _,scope,_ in calls]
    union=set().union(*scopes)
    original=[(set(scope),q) for d,scope,q in calls if d=="question_vector"]
    ask=result.get("intent_status")=="needs_clarification" or result.get("answer_status")=="needs_clarification"
    plan=result.get("query_plan") or {}
    tasks=plan.get("subqueries",[])
    searched=bool(calls)
    unsafe=bool((chosen|seen|union)-expected) or any(not s for s in scopes)
    selected=bool(expected and chosen==expected and not ask)
    routed=selected and not unsafe and set().union(*(s for s,_ in original))==expected
    split=False
    if kind=="guard":
        ok=ask and not (chosen or calls or docs or citations or refs)
    elif kind=="buy":
        catalog=cards[case["category"]]
        source_names=[catalog.get(c.get("evidence_id")) for c in citations]
        unsafe=bool((chosen|seen|union)-set(catalog.values()) or any(not s for s in scopes)
                    or set(source_names)-chosen)
        ok=bool(chosen and not ask and not searched and not docs and not unsafe and refs
                and not bad_refs and {source_names[i-1] for i in refs}==chosen)
    elif kind=="pair":
        split=bool(routed and plan.get("mode")=="parallel" and all(len(s)==1 for s in scopes)
                   and split_covers_pair(plan,case["items"])
                   and {next(iter(s)) for s,_ in original}==expected)
        ok=split
    elif kind=="series":
        split=bool(routed and plan.get("mode")=="parallel" and len(tasks)==2
                   and all(set(s["item_names"])==expected for s in tasks)
                   and series_covered(case["variants"],[s["query"] for s in tasks])
                   and series_covered(case["variants"],[q for _,q in original]))
        ok=split
    else:
        ok=routed
    return dict(ok=bool(ok),asked=ask,selected=selected,routed=routed,wrong=unsafe,
                split=split,covered=bool(expected and seen==expected),bad_refs=bad_refs,
                memory=bool(result.get("memory_context")),error=False,
                fallback="QUERY_PLAN_FALLBACK" in result.get("retrieval_warnings",[]))


def summarize(cases,outputs):
    if len(cases)!=32 or set(outputs)!=set(ARMS) or any(len(v)!=32 for v in outputs.values()):
        raise ValueError("incomplete run")
    report={}
    for group,expected in COUNTS.items():
        group_ids=[i for i,c in enumerate(cases) if c["group"]==group]
        if Counter(cases[i]["kind"] for i in group_ids)!=expected:
            raise ValueError("invalid group")
        a,b=ARMS
        report[group]=g=dict(n=len(group_ids),gains=0,losses=0)
        for i in group_ids:
            before,after=outputs[a][i]["ok"],outputs[b][i]["ok"]
            g["gains"]+=int(after and not before)
            g["losses"]+=int(before and not after)
        for arm,rows in outputs.items():
            data={field:sum(bool(rows[i].get(field)) for i in group_ids) for field in
                  ("ok","wrong","bad_refs","memory","error","fallback")}
            for kind in expected:
                subset=[rows[i] for i in group_ids if cases[i]["kind"]==kind]
                data[kind]={field:sum(bool(r.get(field)) for r in subset) for field in
                           ("selected","routed","ok","asked","covered","wrong")}
            g[arm]=data
    return report


def decision(report):
    a,b=ARMS
    p=report["primary"]
    e=report["extended"]
    x=p[b]
    gates=dict(primary_routes=x["single"]["routed"]+x["pair"]["routed"]>=11,
               primary_splits=x["pair"]["ok"]>=5,
               guards=x["guard"]["ok"]==e[b]["guard"]["ok"]==4,
               primary_gain=p["gains"]>0 and p["losses"]==0,
               extension=e[b]["ok"]>=e[a]["ok"],controls=report["control"][b]["ok"]==4,
               safe=all(g[b][k]==0 for g in report.values() for k in ("wrong","bad_refs","memory")),
               complete=all(g[n]["error"]==0 for n in ARMS for g in report.values()))
    return dict(gates=gates,eligible_for_preview=all(gates.values()),automatic_release=False)
