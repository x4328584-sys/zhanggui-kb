"""冻结开发配置后独立验收。留出集只输出汇总，禁止失败题号、题干、逐题得分和生成文本。"""
import argparse
import asyncio
from dataclasses import asdict
from pathlib import Path
import time

from app.query_process.tuning import P25_PROFILES
from kb.eval.retrieval_metrics import avg
from .common import (Catalog, PRIVATE, MANIFEST, LAB, ROOT, get, save, read, execute, developer_cases, targets,
                     log, fingerprint, source_key, match_evidence, require)
from .answers import judge, aggregate
from .runtime import ask, measured_graph, device_setup, summarize
from .dual import compare

LOCK = LAB/"frozen.json"
FINAL = LAB/"acceptance.json"
DEV_REPORTS = ("fusion.json","dual.json","rescore.json","answers_checked.json","headings.json","subjects.json")
CODE = ["app/query_process/tuning.py","app/query_process/branch_fusion.py",
        "app/query_process/evidence_constraints.py","app/query_process/agent/prompts/answer.py",
        "app/query_process/dialogue/engine.py","app/query_process/dialogue/alignment.py","kb/query_process/main_graph.py",
        "kb/query_process/node_item_name_confirm.py","app/lm/answer_utils.py",
        *["app/query_process/agent/nodes/node_"+name+".py" for name in
          ("search_embedding","search_embedding_hyde","rrf","rerank","answer_output")],
        *["kb/eval/phase25/"+name+".py" for name in ("answers","dual","runtime","accept","common","subjects")]]


def signature(profile):
    from app.lm.answer_utils import load_answer_config
    from app.query_process.agent.nodes.node_search_embedding_hyde import load_hyde_config
    from app.lm.reranker_utils import load_reranker_config
    answer = load_answer_config()
    hyde = load_hyde_config()
    rr = load_reranker_config()
    return dict(profile=profile,parameters=asdict(P25_PROFILES[profile]),manifest=fingerprint(get(MANIFEST)),
        developer_reports={name:fingerprint(get(LAB/name)) for name in DEV_REPORTS},
        sources={name:fingerprint(read(ROOT/name)) for name in CODE},
        settings={"model":answer.model,"temperature":answer.temperature,"hyde":hyde.llm_settings.llm_model,
                  "hyde_tokens":hyde.max_tokens,"rerank_length":rr.max_length,"rerank_batch":rr.batch_size,
                  "web":False,"history":False,"device":"cpu","unit_test_set":"holdout_v2"})


def freeze(profile):
    require(not LOCK.exists() and not FINAL.exists(),"参数已冻结")
    n = len(developer_cases())
    require(len(get(LAB/"dual.json")["cases"]) == n and
            all(len(r)==n for r in get(LAB/"rescore.json")["results"].values()),"开发评测不完整")
    save(LOCK,signature(profile))
    log("已锁定",profile,"开发题数",n,"摘要",fingerprint(get(LOCK))[:12])


def check_lock():
    frozen = get(LOCK)
    require(frozen["profile"] in ("p25-50x8","p25-50x10","p25-subject") and
            fingerprint(signature(frozen["profile"]))==fingerprint(frozen),"独立验收配置发生变化")
    return frozen


def measure_sources(case, result, gold_map):
    gold = {source_key(e) for e in case["evidence"]}
    def keys(rows):
        seen = []
        for doc in rows:
            key = gold_map.get(doc.get("pk"))
            if key is None and doc.get("item_name") and doc.get("source_chunk_id"):
                key = source_key(doc)
            if key is not None and key in seen:
                continue
            seen.append(key)
        return seen
    def hits(rows):
        return [i for i,key in enumerate(keys(rows),1) if key in gold]
    ctx = result.get("context_chunks",[])
    positions = hits(ctx)
    return dict(complete=int(len(positions)==len(gold)),recall=sum(i<=5 for i in positions)/len(gold),
                mrr=1/positions[0] if positions and positions[0]<=5 else 0,
                confirmed=int(set(result.get("item_names",[]))=={n for n,_ in gold}))


async def run():
    device_setup("cpu")
    require(not FINAL.exists(),"验收结果已生成")
    frozen = check_lock()
    cat = Catalog()
    cases = get(PRIVATE)
    dev = developer_cases()
    require(fingerprint(cases)==get(MANIFEST)["holdout"] and
            not targets(dev)&targets(cases) and
            len(cases)==get(MANIFEST)["holdout_count"] and
            all(c["split"]=="holdout_v2" for c in cases),"留出集隔离失败")
    documents = cat.documents({source_key(r) for c in cases for r in c["evidence"]})
    match_evidence(cases,documents.values())
    gold_map = {v["pk"]:k for k,v in documents.items()}
    count = len(cases)
    profile = frozen["profile"]
    mode = "dual10" if profile=="p25-50x10" else "dual8"
    actual, controlled, ratings, times = [],[],[],[]
    errors = clarified = failures = judge_errors = 0
    log("独立验收开始",count,"题。仅显示进度与汇总")
    started = time.monotonic()
    with measured_graph() as graph:
        for i,c in enumerate(cases,1):
            positive = bool(c["evidence"])
            value = dict(complete=0,recall=0,mrr=0,confirmed=0)
            rating = dict(positive=positive,model=False,abstain=False,unsupported=False,citations=False,complete=False)
            if positive:
                pair = compare(c,cat,c["question"],c["item_names"])
                failures += int(pair["status"]!="complete")
                controlled.append(pair[mode])
            try:
                result,stats = await ask(graph,c["question"],profile)
                times.append(stats)
            except Exception:
                errors += 1
                result = None
            if result is not None:
                if positive:
                    value = measure_sources(c,result,gold_map)
                if result["answer_status"]=="needs_clarification":
                    clarified += 1
                else:
                    try:
                        rating.update(await judge(c,result))
                    except Exception:
                        judge_errors += 1
            if positive:
                actual.append(value)
            if result is not None and result["answer_status"]!="needs_clarification" and (
                    rating["model"] or result["answer_status"]=="insufficient_evidence"):
                ratings.append(rating)
            if i%5==0:
                log("独立验收进度",i,"/",count)
    cat.check()
    require(check_lock()==frozen,"测量期间锁变化")
    totals = dict(cases=count,positive=len(actual),negative=count-len(actual),
                  controlled_pool=avg([r["complete_retained"] for r in controlled]),
                  controlled_recall5=avg([r["recall"] for r in controlled]),
                  controlled_hyde_failures=failures,
                  full={k:avg([r[k] for r in actual]) for k in actual[0]},
                  clarified=clarified,errors=errors,judge_errors=judge_errors,
                  quality=aggregate(ratings),scored=len(ratings),
                  all_negative_success=sum(not v["positive"] and v["abstain"] and not v["unsupported"]
                                           for v in ratings),
                  supported_positive=sum(v["positive"] and v["complete"] and not v["unsupported"]
                                         for v in ratings),
                  timing=summarize(times),elapsed=round(time.monotonic()-started,2),frozen=fingerprint(frozen))
    save(FINAL,totals)
    log("汇总写入",FINAL)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description="先锁定开发结果，再独立验收一次")
    parser.add_argument("--freeze",choices=("p25-50x8","p25-50x10","p25-subject"))
    args = parser.parse_args()
    execute(lambda: freeze(args.freeze) if args.freeze else asyncio.run(run()))
