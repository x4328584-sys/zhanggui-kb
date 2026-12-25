"""独立检索评测。用 python -m kb.eval.retrieval_eval 启动，无生成、历史或入库。"""
import argparse
from contextlib import redirect_stderr
from dataclasses import replace
from datetime import datetime
from importlib.metadata import version
import io
import json
import logging
import os
from pathlib import Path
import sys
import time
import traceback
from uuid import uuid4
from app.query_process.tuning import RECALL_PROFILES, RERANK_PROFILES

from .retrieval_data import DATA, ROOT, digest, load_cases, require, snapshot, verify_active
from .retrieval_metrics import grouped, measured, summary
from .retrieval_report import dev_delta, markdown


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def options():
    parser = argparse.ArgumentParser(description="运行掌柜商品检索基线，不调用大模型")
    parser.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
    parser.add_argument("--profile", choices=("baseline", "recall", *RECALL_PROFILES, *RERANK_PROFILES),
                        default="baseline")
    parser.add_argument("--at", type=int, default=5, help="各阶段使用相同的指标截断 K")
    parser.add_argument("--device", choices=("cpu","cuda"), default="cpu")
    parser.add_argument("--case", help="单独复现一条 dev 题，结果不并入正式基线")
    parser.add_argument("--sanitize", action="store_true", help="单题复现时先用客户记忆入口的文本清洗")
    parser.add_argument("--check-only", action="store_true", help="仅核对标注、商品和生效引文")
    parser.add_argument("--accept-frozen", type=Path, metavar="DEV_REPORT",
                        help="仅用于留出验收，须提供冻结的第二阶段完整 dev 报告")
    parser.add_argument("--output", type=Path, default=ROOT/"outputs"/"retrieval_eval")
    args = parser.parse_args()
    if not 1 <= args.at <= 100:
        parser.error("--at 必须在 1 到 100 之间")
    if args.accept_frozen:
        if (args.profile not in RERANK_PROFILES or args.split != "holdout" or args.case
                or args.sanitize or args.check_only or args.device != "cpu" or args.at != 5):
            parser.error("冻结验收只接受第二阶段 CPU 完整留出集")
    elif args.profile != "baseline" and args.split != "dev":
        parser.error("参数对照只用 dev，保留独立验收集")
    if args.case and args.split != "dev":
        parser.error("逐题排查只使用 dev")
    if args.sanitize and not args.case:
        parser.error("入口清洗对照需要 --case")
    return args


def validate_acceptance(frozen, config, versions):
    reference = json.loads((DATA/"retrieval_baseline.json").read_text(encoding="utf-8"))
    require(config["split"] == "holdout" and config["profile"] in RERANK_PROFILES
            and config["device"] == "cpu" and config["at"] == 5
            and frozen["config"] == dict(config, split="dev")
            and frozen["dataset_sha256"] == reference["dev_sha256"]
            and frozen["overall"]["cases"] == reference["split"]["dev"]["cases"]
            and frozen["vs_baseline"]["compatible"]
            and frozen["versions_sha256"] == fingerprint(versions) == reference["versions_sha256"],
            "必须先用相同配置、知识库和模型完成 dev 复测")
    return fingerprint(frozen)


def trial(case, settings, plan, k):
    from app.query_process.agent.nodes.node_search_embedding import perform_embedding_search
    from app.query_process.agent.nodes.node_rrf import node_rrf
    from app.query_process.agent.nodes.node_rerank import node_rerank
    q = case["question"]
    state = {"original_query": q, "rewritten_query": q, "item_names": case["item_names"],
             "retrieval_plan": plan, "query_execution_mode": "live"}
    start = time.perf_counter()
    hits = perform_embedding_search(q, case["item_names"], settings)["chunks"]
    search = time.perf_counter()
    state["embedding_chunks"] = hits
    rrf = node_rrf(state)["rrf_chunks"]
    fused = time.perf_counter()
    rerank = node_rerank({**state, "rrf_chunks": rrf})["reranked_docs"]
    end = time.perf_counter()
    timings = {name: round(seconds*1000, 3) for name, seconds in (
        ("search",search-start), ("rrf",fused-search), ("rerank",end-fused), ("total",end-start))}
    return measured(case, {"rrf": rrf, "rerank": rerank}, timings, k)


def run(args, dest):
    from app.lm.reranker_utils import load_reranker_config, score_pairs
    from app.query_process.agent.nodes import node_search_embedding as search_module
    from app.query_process.agent.nodes.node_rerank import (MIN_TOPK, MAX_TOPK, MIN_RELEVANCE_SCORE,
                                                          SCORE_DROP_THRESHOLD)
    from app.query_process.tuning import current_query_tuning
    from kb.import_process.bge_embeddings import encode_bge_texts
    from kb.milvus_client import milvus_client
    from kb.milvus_versions import VersionRegistry
    cases = load_cases(args.split)
    if args.case:
        cases = [c for c in cases if c["id"] == args.case]
        require(cases, "调参集无此题号")
    if args.sanitize:
        from app.customer_memory.facts import sanitize
        cases = [dict(c, question=sanitize(c["question"])) for c in cases]
        require(all(c["question"] for c in cases), "入口清洗后为空")
    base = search_module.load_search_settings()
    settings = replace(base, bge_device=args.device, bge_fp16=args.device == "cuda" and base.bge_fp16)
    version_db = Path(settings.milvus_version_db)
    require((ROOT/version_db).is_file(), "缺少生效版本表")
    registry = VersionRegistry(settings)
    client = milvus_client.get_client(settings)
    versions, audit = verify_active(cases, registry, client)
    print("[OK] verified", len(cases), audit, flush=True)
    if args.check_only:
        return
    tuning = current_query_tuning()
    plan = {"enabled_directions": ["question_vector"], "rrf_k": 60,
            "rrf_top_k": tuning.rrf_top_k if tuning else 10, "rrf_weights": {"question_vector": 1.0}}
    ranker = load_reranker_config()
    config = {"at": args.at, "profile": args.profile, "split": args.split, "device": args.device,
              "bge_fp16": settings.bge_fp16, "rerank_fp16": args.device == "cuda" and ranker.use_fp16,
              "rerank_batch": ranker.batch_size, "rerank_max_length": ranker.max_length,
              "branch_top_k": tuning.branch_top_k if tuning else search_module.TOP_K,
              "ann_candidate_k": list(tuning.candidate_limits) if tuning else [search_module.TOP_K]*2,
              "weights": list(tuning.ranker_weights if tuning else search_module.RANKER_WEIGHTS), "plan": plan,
              "rerank_min": tuning.rerank_min if tuning else MIN_TOPK, "rerank_max": MAX_TOPK,
              "score_drop": tuning.score_drop if tuning else SCORE_DROP_THRESHOLD,
              "min_relevance": tuning.min_relevance if tuning else MIN_RELEVANCE_SCORE,
              "local_cap": tuning.local_cap if tuning else MAX_TOPK,
              "match_model": bool(tuning and tuning.match_model), "check_units": bool(tuning and tuning.check_units),
              "generation": False, "hyde": False,
              "packages": {p:version(p) for p in ("torch","pymilvus","FlagEmbedding","transformers")}}
    dest.mkdir(parents=True, exist_ok=False)
    print("[INFO] warmup", args.device, "split", args.split, "output", dest, flush=True)
    import torch
    if args.device == "cuda":
        torch.cuda.reset_peak_memory_stats()
    else:
        torch.set_num_threads(min(torch.get_num_threads(), 6))
    config["torch_threads"] = torch.get_num_threads()
    if args.accept_frozen:
        frozen = json.loads(args.accept_frozen.read_text(encoding="utf-8"))
        config["frozen_dev_sha256"] = validate_acceptance(frozen, config, versions)
    if args.case:
        config.update(case=args.case, sanitize=args.sanitize)
    with redirect_stderr(io.StringIO()):
        encode_bge_texts(["查询预热"], settings)
        score_pairs("检索预热", ["模型预热"], ranker)
    started = time.monotonic()
    results = []
    with (dest/"cases.jsonl").open("x", encoding="utf-8") as stream:
        for i, case in enumerate(cases, 1):
            print(f"[INFO] {i}/{len(cases)} {case['id']}", flush=True)
            with redirect_stderr(io.StringIO()):
                row = trial(case, settings, plan, args.at)
            results.append(row)
            print(json.dumps(row, ensure_ascii=False), file=stream, flush=True)
            print(f"[OK] candidates={row['rrf']['retained']} kept={row['rerank']['retained']} "
                  f"ms={row['milliseconds']['total']}", flush=True)
    require(versions == snapshot(registry), "评测期间知识库变化，结果作废")
    report = {"config": config, "dataset_sha256": fingerprint(cases),
              "versions_sha256": fingerprint(versions), "audit": audit,
              "elapsed_seconds": round(time.monotonic()-started,2),
              "peak_cuda_allocated_mib": round(torch.cuda.max_memory_allocated()/2**20,1)
                  if args.device == "cuda" else None,
              "overall": summary(results), **grouped(results)}
    if args.split == "dev" and not args.case:
        baseline = json.loads((DATA/"retrieval_baseline.json").read_text(encoding="utf-8"))
        report["vs_baseline"] = dev_delta(report, baseline)
    tmp = dest/"report.tmp"
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    (dest/"summary.md").write_text(markdown(report), encoding="utf-8")
    tmp.replace(dest/"report.json")
    print("[OK] report", dest/"report.json", flush=True)


def main():
    args = options()
    os.environ.update(HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false", RERANKER_DEVICE=args.device)
    logging.disable(logging.CRITICAL)
    from app.query_process.tuning import use_query_profile
    from kb.milvus_client import milvus_client
    tag = "probe" if args.case else args.split
    dest = args.output/(datetime.now().strftime("%Y%m%d_%H%M%S_")+args.profile+"_"+tag+"_"+uuid4().hex[:6])
    try:
        with use_query_profile(args.profile):
            run(args, dest)
    finally:
        milvus_client.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("[ERROR]", type(error).__name__,
              [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(error.__traceback__)],
              file=sys.stderr)
        raise SystemExit(1)
