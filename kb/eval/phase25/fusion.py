"""每题编码一次，保持融合返回数为 8，统计独立两路的证据位置。"""
from collections import defaultdict
from dataclasses import replace
from app.query_process.branch_fusion import branch_search, fuse_hits
from kb.eval.retrieval_metrics import score_stage, avg
from kb.milvus_client import build_hybrid_search_requests
from kb.milvus_filters import build_milvus_string_in_filter
from .common import Catalog, developer_cases, LAB, get, save, require, log, execute, source_key, P2, read
import json

MODES = ("weighted","rank","protect1","protect2")


def summary(rows):
    pos = [r for r in rows if r["gold_count"]]
    return dict(positive=len(pos), complete=sum(r["complete_retained"] for r in pos),
                recall=avg([r["recall"] for r in pos]), mrr=avg([r["rr"] for r in pos]),
                missing=[r["id"] for r in pos if not r["complete_retained"]])


def main():
    import torch
    from kb.import_process.bge_embeddings import encode_bge_texts
    torch.set_num_threads(6)
    cat = Catalog()
    cases = developer_cases()
    settings = replace(cat.s, bge_device="cpu", bge_fp16=False)
    old = {r["id"]:r["rrf"] for name in P2 for r in map(json.loads,
           read(LAB.parent/name/"cases.jsonl").splitlines())}
    profiles = defaultdict(list)
    diagnostics = {}
    log("CPU 对照开始",len(cases),"题")
    for i,c in enumerate(cases,1):
        gold = {source_key(e) for e in c["evidence"]}
        scope = c["item_names"]
        v = encode_bge_texts([c["question"]],settings)
        expr = build_milvus_string_in_filter("item_name", scope) if scope else None
        for dk in (25,50):
            req = build_hybrid_search_requests(v["dense"][0],v["sparse"][0],
                      dense_params={"metric_type":cat.metric},sparse_params={"metric_type":"IP"},
                      expr=expr,limit=8,dense_limit=dk,sparse_limit=25)
            hits = branch_search(cat.client,settings,req,(.8,.2),["item_name","source_chunk_id"],
                                 8,"weighted",audit=True)
            if dk==25:
                diagnostics[c["id"]] = {key:[j for j,h in enumerate(way,1) if source_key(h["entity"]) in gold]
                                        for key,way in zip(("dense","sparse","weighted"),hits)}
            for mode in MODES:
                picked = [h["entity"] for h in fuse_hits(*hits,8,mode)]
                require(all(not scope or h["item_name"] in scope for h in picked),"商品越界")
                score = score_stage(gold,picked,5)
                if dk==25 and mode=="weighted":
                    require(score==old[c["id"]],"原候选未复现")
                profiles[f"{mode}-{dk}"].append(dict(id=c["id"],gold_count=len(gold),**score))
        if i%5==0:
            log("完成",i,"/",len(cases))
    cat.check()
    totals = {name:summary(rows) for name,rows in profiles.items()}
    save(LAB/"fusion.json",dict(summary=totals,diagnostics=diagnostics,profiles=profiles))
    for n,r in totals.items():
        log(n,r["complete"],r["recall"],r["mrr"],r["missing"])


if __name__=="__main__":
    execute(main)
