"""第一阶段只评估 RRF 候选池。先筛选预算，再由 retrieval_eval 单独实测重排。"""
import argparse
from contextlib import redirect_stderr
from dataclasses import replace
from datetime import datetime
import io
import json
import logging
import os
from pathlib import Path
import sys
import time
import traceback
from uuid import uuid4

from app.query_process.tuning import RECALL_PROFILES, current_query_tuning, use_query_profile
from .retrieval_data import DATA, ROOT, load_cases, require, snapshot, source_key, verify_active
from .retrieval_eval import fingerprint
from .retrieval_metrics import avg, latency, score_stage


def summarize(rows):
    positive = [r for r in rows if r["gold_count"]]
    return {"positive_count": len(positive), "case_count": len(rows),
            "all_evidence_retained": avg([r["complete_retained"] for r in positive]),
            "all_evidence_at_5": avg([r["all_hit"] for r in positive]),
            "recall_at_5": avg([r["recall"] for r in positive]),
            "mrr_at_5": avg([r["rr"] for r in positive]),
            "mean_candidates": avg([r["retained"] for r in rows]),
            "incomplete_pool": [r["id"] for r in positive if not r["complete_retained"]],
            "incomplete_top5": [r["id"] for r in positive if not r["all_hit"]],
            "retrieval_ms": latency([r["ms"] for r in rows])}


def sweep_markdown(report):
    profiles = report["profiles"]
    lines = ["# 第一阶段 · 纯召回对照", "",
             f"调参集 {profiles['baseline']['case_count']} 题，共 {len(profiles)} 组。"
             "每题只编码一次，各组分别查询同一生效集合。关闭 HyDE、历史、联网和生成。"
             "本表只测到 RRF，重排后质量须另看同设备完整复测。", "",
             "| 配置 | Dense / Sparse | 融合 / RRF | 权重 | 完整池齐全率 | Recall@5 | MRR@5 | P50 / P95（毫秒） | 完整池未齐题号 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---|"]
    for name, p in profiles.items():
        a,b = p["ann_candidate_k"]
        w1,w2 = p["weights"]
        elapsed = p["retrieval_ms"]
        missing = "、".join(p["incomplete_pool"]) or "无"
        lines.append(f"| {name} | {a} / {b} | {p['branch_top_k']} / {p['rrf_top_k']} | "
                     f"{w1} / {w2} | {p['all_evidence_retained']:.2%} | "
                     f"{p['recall_at_5']:.2%} | {p['mrr_at_5']:.4f} | "
                     f"{elapsed['p50']:.2f} / {elapsed['p95']:.2f} | {missing} |")
    lines += ["", "完整池齐全率以有标准证据的题目为分母。计时只覆盖混合检索及 RRF，"
              "不含编码、集合检查和重排。单分支下 RRF 上限高于融合返回数时不会产生更多候选。",
              "", "详见[逐题来源及位置](cases.jsonl)和[实验参数与汇总](report.json)。", ""]
    return "\n".join(lines)


def profile_info():
    from app.query_process.agent.nodes.node_search_embedding import RANKER_WEIGHTS, TOP_K
    from app.query_process.agent.nodes.node_rerank import (MAX_TOPK, MIN_RELEVANCE_SCORE, MIN_TOPK,
                                                          SCORE_DROP_THRESHOLD)
    t = current_query_tuning()
    lock = [t.rerank_min if t else MIN_TOPK, t.score_drop if t else SCORE_DROP_THRESHOLD,
            t.min_relevance if t else MIN_RELEVANCE_SCORE, t.local_cap if t else MAX_TOPK]
    require(not t or not (t.match_model or t.check_units), "纯召回不启用证据约束")
    require(lock == [1, .10, .10, 10], "重排参数和第零阶段不符")
    return {"ann_candidate_k": list(t.candidate_limits) if t else [TOP_K]*2,
            "branch_top_k": t.branch_top_k if t else TOP_K, "rrf_top_k": t.rrf_top_k if t else 10,
            "weights": list(t.ranker_weights if t else RANKER_WEIGHTS), "rerank_lock": lock}


def run_sweep(client, settings, cases, dest):
    from app.query_process.agent.nodes.node_search_embedding import inspect_search_collection, search_encoded
    from app.query_process.agent.nodes.node_rrf import node_rrf
    from kb.import_process.bge_embeddings import encode_bge_texts
    from kb.milvus_versions import VersionRegistry
    require(cases and all(c["split"] == "dev" for c in cases), "筛选只能读取调参集")
    registry = VersionRegistry(settings)
    versions, audit = verify_active(cases, registry, client)
    baseline = json.loads((DATA/"retrieval_baseline.json").read_text(encoding="utf-8"))
    require(fingerprint(cases) == baseline["dev_sha256"] and
            fingerprint(versions) == baseline["versions_sha256"], "题库或版本已改变")
    metric = inspect_search_collection(client, settings, settings.embedding_dimension)
    profiles = ["baseline", *RECALL_PROFILES]
    config = {}
    for name in profiles:
        with use_query_profile(name):
            config[name] = profile_info()
    rows = {name: [] for name in profiles}
    dest.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    print("[INFO] cases",len(cases),"profiles",len(profiles),"output",dest,flush=True)
    with (dest/"cases.jsonl").open("x", encoding="utf-8") as handle:
        for index,case in enumerate(cases):
            gold = {source_key(e) for e in case["evidence"]}
            # 每题独立编码一次。轮换配置顺序，不重复使用 Milvus 的命中结果。
            with redirect_stderr(io.StringIO()):
                vectors = encode_bge_texts([case["question"]],settings)
            require(len(vectors["dense"]) == len(vectors["sparse"]) == 1 and
                    len(vectors["dense"][0]) == settings.embedding_dimension, "查询向量形状与集合不符")
            shift = index % len(profiles)
            for name in profiles[shift:]+profiles[:shift]:
                with use_query_profile(name):
                    start = time.perf_counter()
                    hits = search_encoded(client,settings,case["item_names"],
                                          vectors["dense"][0],vectors["sparse"][0],metric)
                    plan = {"enabled_directions":["question_vector"], "rrf_k":60,
                            "rrf_top_k":config[name]["rrf_top_k"],"rrf_weights":{"question_vector":1.0}}
                    pool = node_rrf({"embedding_chunks":hits,"retrieval_plan":plan})["rrf_chunks"]
                    elapsed = round((time.perf_counter()-start)*1000,3)
                row = {"profile":name,"id":case["id"],"ms":elapsed,"gold_count":len(gold),
                       **score_stage(gold,pool,5)}
                print(json.dumps(row,ensure_ascii=False), file=handle)
                rows[name].append(row)
            handle.flush()
            print(f"[OK] {index+1}/{len(cases)} {case['id']} elapsed={time.monotonic()-started:.1f}s",
                  flush=True)
    require(versions == snapshot(registry), "筛选期间生效版本变化")
    report = {"dataset_sha256":fingerprint(cases),"versions_sha256":fingerprint(versions),
              "audit":audit,"device":"cpu","at":5,"reranked":False,"hyde":False,
              "elapsed_seconds":round(time.monotonic()-started, 2),
              "generation":False,"bge_fp16":settings.bge_fp16,
              "ranking_stage":"rrf", "rrf_k":60, "split":"dev",
              "profiles":{name:{**config[name],**summarize(rows[name])} for name in profiles}}
    (dest/"summary.md").write_text(sweep_markdown(report),encoding="utf-8")
    tmp = dest/"report.tmp"
    tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(dest/"report.json")
    print("[OK] completed",dest,flush=True)


def main():
    parser = argparse.ArgumentParser(description="纯召回开发集对照，复用编码，逐组独立查询 Milvus")
    parser.add_argument("--output",type=Path,default=ROOT/"outputs"/"retrieval_eval")
    args=parser.parse_args()
    logging.disable(logging.CRITICAL)
    os.environ.update(HF_HUB_OFFLINE="1",TOKENIZERS_PARALLELISM="false")
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from kb.milvus_client import milvus_client
    import torch
    torch.set_num_threads(min(torch.get_num_threads(),6))
    settings = replace(load_search_settings(),bge_device="cpu",bge_fp16=False)
    require((ROOT/Path(settings.milvus_version_db)).is_file(), "缺少版本表")
    dest=args.output/(datetime.now().strftime("%Y%m%d_%H%M%S_sweep_dev_")+uuid4().hex[:6])
    try:
        run_sweep(milvus_client.get_client(settings),settings,load_cases("dev"),dest)
    finally:
        milvus_client.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("[ERROR]", type(error).__name__,
              [(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(error.__traceback__)],
              file=sys.stderr)
        raise SystemExit(1)
