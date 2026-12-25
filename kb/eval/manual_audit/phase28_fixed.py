"""固定上次 P27 证据，隔离回答改动，核对每个引用编号与手册来源。"""
import asyncio
from datetime import datetime
import os
from types import SimpleNamespace

from .gpu_preview import ROOT, AUDIT, failure
from .catalog import active, execute, info
from .validation import LOCK, NEW, load_suite, pack
from .validate_answers import restore
from .verify_markers import assess
from kb.eval.phase25.common import get, save

OUT = ROOT/"p28_20261219"
PRIOR = ROOT/"p27_20261215"/"independent.json"
ANSWER = "p28-answer"
MULTI = (("S1","S2"),("C1","S3","S5"),("T4","T1","T5"))


def replay_rows(cases):
    prior = get(PRIOR)
    if not prior["verified"] or prior["seal"] != LOCK:
        raise ValueError("unverified source")
    rows = prior["results"]
    if [r["id"] for r in rows] != [c["id"] for c in cases]:
        raise ValueError("case mismatch")
    return {r["id"]:r for r in rows}


def make_state(group, frozen, catalog, collection):
    """按原文重建单题或跨手册子题。只向模型提供当时入选的片段与问题。"""
    tasks, picked = [], []
    for i, case in enumerate(group,1):
        qid = f"q{i}"
        source = catalog[case["version"]]
        rows = restore(frozen[case["id"]][NEW]["kept"],source,NEW,collection)
        tasks.append(dict(id=qid,query=case["query"],item_names=[case["item"]]))
        if len(group)>1:
            for d in rows:
                d.update(covered_subquery_ids=[qid],subquery_scores={qid:d["rerank_score"]})
        picked.extend(rows)
    question = group[0]["query"] if len(group)==1 else "请分别回答以下问题。\n"+"\n".join(
        c["item"]+"，"+c["query"] for c in group)
    state = dict(original_query=question,rewritten_query=question,
                 item_names=[c["item"] for c in group],chat_history=[],reranked_docs=picked,is_stream=True)
    if len(group)>1:
        state.update(query_plan=dict(mode="parallel",subqueries=tasks),
                     subquery_results={t["id"]:dict(status="complete") for t in tasks})
    return state


def verify_docs(group, frozen, catalog, docs):
    if len(group)==1:
        c = group[0]
        expected = frozen[c["id"]][NEW]
        actual = pack(docs,c,catalog[c["version"]])
        if any(expected[k]!=v for k,v in actual.items()):
            raise ValueError("evidence changed")
    else:
        for i,c in enumerate(group,1):
            scoped = [d for d in docs if f"q{i}" in d.get("covered_subquery_ids",[])]
            if not scoped:
                raise ValueError("missing subquery")
            pack(scoped,c,catalog[c["version"]])
        if any(len(d.get("covered_subquery_ids",[]))!=1 for d in docs):
            raise ValueError("unexpected scope")
    if len(docs)>10 or sum(len(d["text"])+len(d.get("section_path","")) for d in docs)>24000:
        raise ValueError("budget")
    return [(d["evidence_id"],d["text"],d.get("section_path","")) for d in docs]


async def generate(group, frozen, catalog, collection, profile):
    from app.query_process.agent.nodes.node_answer_output import node_answer_output
    from app.query_process.tuning import use_query_profile
    from app.query_process.manual_metrics import observe
    from kb.query_process.context import QueryContext
    from kb.eval.phase25.answers import judge
    import re

    state = make_state(group,frozen,catalog,collection)
    streamed = []
    async def emit(event,data):
        if event=="delta":
            streamed.append(data["text"])
    context = QueryContext(emit=emit,allow_web_search=False,defer_answer_persistence=True)
    with use_query_profile(profile), observe(profile,request_usage=True) as meter:
        result = await node_answer_output(state,SimpleNamespace(context=context))
    docs = result["context_chunks"]
    identity = verify_docs(group,frozen,catalog,docs)
    if (result["history_assistant_saved"] or result["answer"]!="".join(streamed)
            or [d["evidence_id"] for d in docs]!=[c["evidence_id"] for c in result["answer_citations"]]):
        raise ValueError("stream, history or citation change")
    row = dict(profile=profile,code="+".join(c["id"] for c in group),**meter.values)
    if len(group)==1:
        row.update(assess(group[0],result))
    else:
        numbers = {int(v) for v in re.findall(r"\[(\d+)\]",result["answer"])}
        row["all_items_cited"] = set(state["item_names"])=={
            d["item_name"] for i,d in enumerate(docs,1) if i in numbers}
    # 裁判与生成互相隔离，参考答案仅交给裁判。裁判失败不替代确定性指标。
    evidence = [dict(quote=" / ".join([g["heading"],*g["terms"]]).strip(" /"))
                for case in group for g in case["gold"]]
    view = [{**d,"text":(d.get("section_path","")+"\n"+d["text"]).strip()} for d in docs]
    try:
        row["judge"] = await judge(dict(question=state["original_query"],evidence=evidence),
                                   {**result,"context_chunks":view})
    except Exception as exc:
        row["judge_error"] = failure(exc)
    return row,identity


async def run():
    os.environ["ANSWER_LLM_TEMPERATURE"]="0"
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from kb.milvus_client import milvus_client
    before,cases,catalog = load_suite(AUDIT)
    collection = load_search_settings().milvus_chunk_collection
    frozen = replay_rows(cases)
    items = {c["id"]:c for c in cases}
    groups = [(c,) for c in cases]+[tuple(items[k] for k in group) for group in MULTI]
    path = OUT/("fixed_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    report = dict(verified=False,rows=[],errors=[])
    async def pair(i,group):
        ordered = (NEW,ANSWER) if i%2==0 else (ANSWER,NEW)
        try:
            first,x = await generate(group,frozen,catalog,collection,ordered[0])
            second,y = await generate(group,frozen,catalog,collection,ordered[1])
            if x!=y:
                raise ValueError("paired evidence mismatch")
            report["rows"].extend([first,second])
        except Exception as exc:
            report["errors"].append(dict(code=group[0]["id"],**failure(exc)))
    try:
        for start in range(0,len(groups),4):
            await asyncio.gather(*(pair(i,groups[i]) for i in range(start,min(start+4,len(groups)))))
            save(path,report)
            info(f"paired answers={len(report['rows'])} errors={len(report['errors'])}")
        report["verified"] = len(report["rows"])==len(groups)*2 and before==active()
        save(path,report)
        if not report["verified"]:
            raise RuntimeError("replay failed")
        info("fixed evidence verified "+path.name)
    finally:
        milvus_client.close()


if __name__=="__main__":
    execute(lambda:asyncio.run(run()))
