"""开发集对照，原问题和 HyDE 同一商品范围，外层 RRF 固定 10。"""
import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4
from app.query_process.agent.nodes.node_item_name_confirm import node_item_name_confirm
from app.query_process.agent.nodes.node_search_embedding import perform_embedding_search
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from app.query_process.agent.nodes.node_rrf import node_rrf
from app.query_process.tuning import use_query_profile
from kb.query_process.context import QueryContext
from kb.eval.retrieval_metrics import score_stage
from .fusion import summary
from .common import Catalog, developer_cases, LAB, get, save, execute, log, source_key, require


def compare(c, cat, q, names):
    gold = {source_key(e) for e in c["evidence"]}
    plan = dict(enabled_directions=["question_vector","hyde_vector"],rrf_k=60,rrf_top_k=10,
                rrf_weights={"question_vector":1.,"hyde_vector":1.})
    state = dict(original_query=c["question"], rewritten_query=q, item_names=names,
                 retrieval_plan=plan, query_execution_mode="live")
    with use_query_profile("p25-50x10"):
        docs = perform_embedding_search(q, names, cat.s)["chunks"]
        hypo = node_search_embedding_hyde(state)
        h = hypo["hyde_embedding_chunks"]
        outcome = hypo["retrieval_results"]["hyde_vector"]["status"]
        joined = node_rrf(dict(state,embedding_chunks=docs,hyde_embedding_chunks=h))["rrf_chunks"]
        original = node_rrf(dict(state,embedding_chunks=docs[:8],hyde_embedding_chunks=h[:8]))["rrf_chunks"]
    def metric(items):
        require(all(not names or r["item_name"] in names for r in items),"商品越界")
        return dict(id=c["id"], gold_count=len(gold),**score_stage(gold,items,5))
    return dict(single8=metric(docs[:8]),single10=metric(docs),hyde10=metric(h),
                dual8=metric(original), dual10=metric(joined),status=outcome)


async def run():
    cat = Catalog()
    records = {}
    subject = {}
    cases = developer_cases()
    for i,c in enumerate(cases,1):
        code = c["id"]
        q = c["question"]
        records[code] = compare(c,cat,q,c["item_names"])
        if not c["item_names"] or code in ("N02","D03"):
            state = dict(original_query=q,original_question=q,task_id=uuid4().hex,chat_history=[])
            runtime = SimpleNamespace(context=QueryContext(defer_answer_persistence=True,allow_web_search=False))
            with use_query_profile("p25-50x10"):
                answer = await node_item_name_confirm(state, runtime)
            names = answer.get("item_names",[])
            subject[code] = dict(confirmed=len(names),exact=set(names)=={x["item_name"] for x in c["evidence"]},
                                 status=answer.get("intent_status"),rewritten=q!=answer.get("rewritten_query"))
            if names and answer.get("rewritten_query") and not answer.get("answer"):
                subject[code]["retrieved"] = compare(c,cat,answer["rewritten_query"],names)
        if i%5==0:
            log("主分支与 HyDE",i,"/",len(cases))
            save(LAB/"dual.partial.json",dict(cases=records,subject=subject))
    cat.check()
    totals = {key:summary([v[key] for v in records.values()])
              for key in ("single8","single10","hyde10","dual8","dual10")}
    statuses = [r["status"] for r in records.values()]
    log("HyDE 成功",statuses.count("complete"),"失败",statuses.count("failed"))
    for key,val in totals.items():
        log(key,val["complete"],val["recall"],val["mrr"],val["missing"])
    save(LAB/"dual.json",dict(summary=totals,cases=records,subject=subject))


def main():
    import torch
    torch.set_num_threads(6)
    os.environ.update(BGE_M3_DEVICE="cpu",BGE_M3_USE_FP16="false")
    asyncio.run(run())


if __name__=="__main__":
    execute(main)
