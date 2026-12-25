"""掌柜智库问答评估：主图推理、五维裁判、逐题诊断和同题复测。"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from app.query_process.tuning import PROFILES, use_query_profile
from kb.eval.report import (
    METRICS, compare_runs, fingerprint, load_cache, save_json, step_2_load_test_samples_from_csv,
    step_6_export_results_and_bad_cases, validate_outputs,
)
from workflow_logging import configure_logging, logger, log_step


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=ROOT / "kb/eval/eval_doc/qa.csv")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--max-workers", type=int, default=2)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local-only", dest="local_only", action="store_true", default=True)
    mode.add_argument("--include-web", dest="local_only", action="store_false")
    parser.add_argument("--profile", choices=PROFILES, default="baseline")
    parser.add_argument("--from-cache", type=Path, metavar="PIPELINE_CACHE_JSON")
    parser.add_argument("--compare-to", type=Path, metavar="BASELINE_DIR")
    args = parser.parse_args(argv)
    if args.max_workers < 1 or not 0 <= args.threshold <= 1 or (args.limit is not None and args.limit < 1):
        parser.error("limit/max-workers 必须为正整数，threshold 须在 [0,1] 范围内")
    return args


@log_step
def run_evaluation(args, directory):
    from kb.eval.judge import (judge_config_signature, step_1_init_eval_components,
                               step_4_build_dataset, step_5_run_ragas_evaluation)
    from kb.eval.pipeline import step_3_run_pipeline

    samples = step_2_load_test_samples_from_csv(args.csv, args.limit)
    identity = {"dataset_sha256": fingerprint(samples), "local_only": args.local_only, "profile": args.profile}
    run = {**identity, "judge_signature": judge_config_signature()}
    baseline = None
    if args.compare_to:
        baseline = json.loads((args.compare_to / "summary.json").read_text(encoding="utf-8"))
        if any(baseline.get(k) != run[k] for k in ("dataset_sha256", "local_only", "judge_signature")):
            raise ValueError("基线题集、来源模式或裁判配置与当前轮次不一致")

    # 显式缓存路径缺失/错配时直接报错，避免意外发起真实检索或重复计费。
    cached = load_cache(args.from_cache, identity, len(samples)) if args.from_cache else None
    llm, embeddings, metrics = step_1_init_eval_components()
    if cached is None:
        with use_query_profile(args.profile):
            outputs = asyncio.run(step_3_run_pipeline([row["question"] for row in samples],
                                                       local_only=args.local_only))
    else:
        outputs = cached
    validate_outputs(outputs, len(samples))
    save_json(directory / "pipeline_cache.json", {"format_version": 1, "identity": identity, "pipeline": outputs})

    # 运行失败的题保留在结果中，不把空回答或虚构错误文本交给裁判。
    indices = [i for i, status in enumerate(outputs["answer_status"])
               if not status.startswith("error:") and outputs["answer"][i].strip()]
    scores = [dict.fromkeys(METRICS) for _ in samples]
    if indices:
        subset = {k: [outputs[k][i] for i in indices] for k in ("answer", "contexts", "answer_status")}
        dataset = step_4_build_dataset([samples[i] for i in indices], subset)
        result = step_5_run_ragas_evaluation(dataset, metrics, llm, embeddings, args.max_workers)
        judged = result.to_pandas().loc[:, list(METRICS)].to_dict("records")
        for i, row in zip(indices, judged, strict=True):
            scores[i] = row
    summary = step_6_export_results_and_bad_cases(samples, outputs, scores, directory, args.threshold, run)
    if baseline is not None:
        compare_runs(baseline, summary, directory)
    return summary


def main(argv=None):
    args = arguments(argv)
    directory = args.output_dir or ROOT / "outputs/eval" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / "summary.json").exists():
        print("该目录已有评测结果，请使用新的 --output-dir。", file=sys.stderr)
        return 2
    configure_logging(directory)
    load_dotenv(ROOT / ".env", override=False)
    # CLI 离线报告只输出到当前目录，关闭库对外部追踪服务的默认/继承配置。
    for name in ("LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING", "LANGCHAIN_TRACING"):
        os.environ[name] = "false"
    os.environ["RAGAS_DO_NOT_TRACK"] = "true"
    os.environ["HF_DATASETS_DISABLE_PROGRESS_BARS"] = "1"
    from kb.milvus_client import milvus_client
    try:
        summary = run_evaluation(args, directory)
        print(json.dumps({"目录": str(directory), "均分": summary["means"],
                          "有效题数": summary["valid_counts"], "待复核": summary["bad_cases"]}, ensure_ascii=False))
        return 0 if all(n == summary["samples"] for n in summary["valid_counts"].values()) else 1
    except Exception as exc:
        logger.error("[eval_cli] 未完成 | 类型=%s | 目录=%s", type(exc).__name__, directory)
        return 2
    finally:
        milvus_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
