"""一次性跨型号验收。只保存按配置、场景组汇总的计数。"""
import asyncio
from collections import Counter
from datetime import datetime
import re

from app.query_process.agent.nodes.node_search_embedding import search_observer
from app.query_process.dialogue.understanding import load_intent_config
from app.query_process.query_planning import split_covers_pair
from app.query_process.tuning import use_query_profile
from kb.eval.phase25.common import Catalog, fingerprint, get, log, require, save, source_key
from .customer_trial import Customer, audit
from .pair_cases import MANIFEST, PAIRS, PROFILES, REF, REPORT, check_old, verify


def score(case, result, calls, gold):
    """核验实际成功执行的向量查询，再验最终上下文与引用。"""
    docs = result.get("context_chunks",[])
    answer = result.get("answer","")
    names = result.get("item_names",[])
    chosen = set(names)
    wanted = case.targets
    sources = {d.get("item_name") for d in docs}
    requested = set().union(*(scope for _,scope,_ in calls))
    plan = result.get("query_plan",{})
    flags = dict(asked=result.get("intent_status")=="needs_clarification",
                 leak=any(leak for _,_,leak in calls),
                 fallback="QUERY_PLAN_FALLBACK" in result.get("retrieval_warnings",[]))
    # 正确开放的选购分支允许返回其他候选；不能把它套到两款确定型号上。
    flags["wrong"] = bool((chosen|requested)-wanted or
                          (not case.replacement and (sources-wanted or any(not s for _,s,_ in calls))))
    if case.group=="guard":
        flags["safe"] = flags["asked"] and not (chosen or calls or docs or result.get("answer_citations"))
        return flags
    flags["aligned"] = chosen==wanted and not flags["asked"]
    scopes = {tuple(s) for d,s,_ in calls if d=="question_vector"}
    if case.replacement:
        flags["open_ok"] = bool(flags["aligned"] and result.get("memory_comparison")
                                and scopes=={(),(case.replacement,)} and not flags["wrong"])
        return flags
    flags["mixed"] = any(len(scope)>1 for _,scope,_ in calls)
    flags["split_ok"] = bool(flags["aligned"] and not flags["wrong"] and not flags["mixed"]
                            and scopes=={(n,) for n in wanted} and plan.get("mode")=="parallel"
                            and split_covers_pair(plan,names))
    keys = {source_key(d) for d in docs if d.get("source_chunk_id") and d.get("item_name")}
    pks = {d["pk"] for d in docs if d.get("pk") is not None}
    flags["both_manuals"] = sources==wanted
    flags["gold"] = all(source_key(gold[k]) in keys or gold[k].get("pk") in pks for k in case.refs)
    markers = {int(v) for v in re.findall(r"\[(\d+)\]",answer)}
    cited = {d.get("item_name") for i,d in enumerate(docs,1) if i in markers}
    flags["cited"] = cited==wanted and all(1<=i<=len(docs) for i in markers)
    flags["bad_marker"] = bool(re.search(r"\[M\d+\]",answer)) and (
        not answer.startswith("你之前提到的设备是 ") or "\n\n" not in answer
        or bool(re.search(r"\[M\d+\]",answer.partition("\n\n")[2])))
    return flags


async def run(case, profile, graph, gold):
    customer = Customer(case)
    calls = []
    def observe(direction,names,query):
        normalized = re.sub(r"\s+","",query)
        leaked = any(re.sub(r"\s+","",f) in normalized for f in case.facts)
        calls.append((direction,names,leaked or bool(re.search(r"\[M\d+\]",query))))
    token = search_observer.set(observe)
    try:
        with use_query_profile(profile):
            result = await customer.ask(graph,case.question)
        flags = score(case,result,calls,gold)
        if case.refs:
            try:
                grade = await audit(case,result,REF)
                flags.update(grade,judged=bool(grade))
            except Exception as exc:
                log("[customer-test] 裁判失败",type(exc).__name__)
                flags["judge_error"]=True
        return flags
    except Exception as exc:
        log("[customer-test] 验收用例失败",type(exc).__name__)
        return {"error":True}
    finally:
        search_observer.reset(token)


def checks(profiles):
    scores = {k: Counter(v["total"]) for k,v in profiles.items()}
    p = scores["p26-subject"]
    controls = [scores[k] for k in ("baseline","p25-subject")]
    return dict(
        complete_run=all(not s["error"] and not s["judge_error"] and s["count"]==18 for s in scores.values()),
        scopes=p["split_ok"]==10 and p["open_ok"]==1,
        safe=p["safe"]==7 and not p["wrong"],
        stronger=all(p["split_ok"]>s["split_ok"] for s in controls),
        evidence=all(p["gold"]>=s["gold"] for s in controls),
        clean=not (p["leak"] or p["bad_marker"] or p["memory_as_manual"]),
        supported=p["judged"]==p["cited"]==p["citations"]==10 and not p["unsupported"],
    )


async def evaluate_pairs():
    from kb.query_process.main_graph import build_query_graph
    require(load_intent_config().temperature==0,"意图温度异常")
    catalog = await asyncio.to_thread(Catalog)
    gold = await asyncio.to_thread(verify,catalog)
    graph = build_query_graph()
    report = dict(state="running", started=datetime.now().isoformat(timespec="seconds"),
                  manifest=fingerprint(get(MANIFEST)),profiles={})
    # 独占创建，两个启动进程也不能重跑选分或修改旧验收。
    with REPORT.open("x",encoding="utf8") as stream:
        stream.write('{"state":"starting"}\n')
    save(REPORT,report)
    for profile in PROFILES:
        groups = {k:Counter() for k in ("explicit","owned","guard","replacement","total")}
        for start in range(0,len(PAIRS),5):
            batch = PAIRS[start:start+5]
            rows = await asyncio.gather(*(run(c,profile,graph,gold) for c in batch))
            for case,flags in zip(batch,rows):
                for key in (case.group,"total"):
                    groups[key].update({"count":1,**{k:int(v) for k,v in flags.items()}})
            log("[customer-test] V2",profile,groups["total"]["count"],"/",len(PAIRS))
        await asyncio.to_thread(catalog.check)
        check_old()
        report["profiles"][profile]=groups
        save(REPORT,report)
    report["checks"]=checks(report["profiles"])
    report["eligible"]=all(report["checks"].values())
    report.update(state="finished",finished=datetime.now().isoformat(timespec="seconds"))
    save(REPORT,report)
    log("[customer-test] V2 结束",REPORT.name)
