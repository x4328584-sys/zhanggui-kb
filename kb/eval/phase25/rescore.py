"""沿用相同问题与相同已发布来源的原始 CPU 分数，缺失部分用原模型补齐。"""
from dataclasses import replace
from kb.eval.rerank_scores import read_reference, read_documents
from kb.eval.rerank_sweep import validate_scores
from kb.eval.retrieval_metrics import score_stage
from app.query_process.agent.nodes.node_rerank import score_documents, select_evidence
from app.query_process.tuning import use_query_profile
from app.lm.reranker_utils import load_reranker_config
from .common import (Catalog,developer_cases,LAB,get,load_cases,save,execute,log,source_key,require)
from .fusion import summary


def main():
    import torch
    torch.set_num_threads(4)
    cat = Catalog()
    ref = LAB.parent/"20261214_222000_p1-25x8_dev_ad2755"
    scores = LAB.parent/"20261214_223520_scores_dev_5d95b4"
    report,original = read_reference(ref,load_cases("dev"))
    prior = validate_scores(scores,report,original)
    cache = {(row["id"],source_key(r)):r["score"] for row in prior for r in row["scores"]}
    config = replace(load_reranker_config(),device="cpu",use_fp16=False)
    require((config.batch_size,config.max_length)==(report["config"]["rerank_batch"],
             report["config"]["rerank_max_length"]),"打分参数改变")
    source = get(LAB/"dual.json")
    cases = developer_cases()
    modes = ["single8","single10","dual8","dual10"]
    docs = read_documents(cat.reg,cat.client,[{"rrf":r[mode]} for r in source["cases"].values() for mode in modes])
    out = {key:[] for key in modes}
    initial = len(cache)
    log("补打分开始",len(cases),"题")
    with use_query_profile("p25-50x8"):
        for i,case in enumerate(cases,1):
            code = case["id"]
            q = case["question"]
            data = source["cases"][code]
            keys = {source_key(h) for key in modes for h in data[key]["ranking"]}
            missing = [docs[k] for k in sorted(keys) if (code,k) not in cache]
            for r in score_documents(q,missing,config):
                cache[(code,source_key(r["doc"]))] = r["score"]
            for mode in modes:
                ranked = [{"doc":docs[source_key(h)],"score":cache[(code,source_key(h))]}
                          for h in data[mode]["ranking"]]
                ranked.sort(key=lambda r:-r["score"])
                chosen = select_evidence(ranked,query=q,item_names=case["item_names"])
                gold = {source_key(r) for r in case["evidence"]}
                row = score_stage(gold,[r["doc"] for r in chosen],5)
                out[mode].append(dict(id=code,gold_count=len(gold),**row))
            if i%5==0:
                log("已完成",i,"新增分数",len(cache)-initial)
                save(LAB/"rescore.partial.json",out)
    cat.check()
    totals = {name:summary(rows) for name,rows in out.items()}
    save(LAB/"rescore.json",dict(results=out,summary=totals,new_scores=len(cache)-initial))
    log("完成",totals)


if __name__=="__main__":
    execute(main)
