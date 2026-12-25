"""在锁定的 dev 分数上对照重排策略。不重新编码、检索、打分或生成。"""
import argparse
from dataclasses import asdict
from datetime import datetime
from itertools import product
import json
import logging
from pathlib import Path
import sys
import time
import traceback
from uuid import uuid4

from app.query_process.tuning import RERANK_PROFILES, rerank_only
from .rerank_scores import read_documents, read_json, read_reference
from .retrieval_data import ROOT, load_cases, require, snapshot, source_key
from .retrieval_eval import fingerprint
from .retrieval_metrics import avg, score_stage


def strategies():
    yield "p1-25x8", rerank_only()
    for floor, gap, minimum in product((.10, .20, .30, .40, .50, .65, .75), (.10, .15, .20), (1, 2, 3)):
        if (floor, gap, minimum) != (.10, .10, 1):
            yield f"floor{floor:.2f}-gap{gap:.2f}-min{minimum}", rerank_only(
                floor=floor, gap=gap, minimum=minimum)
    yield "cap5", rerank_only(cap=5)
    yield from RERANK_PROFILES.items()


def validate_scores(folder, report, rows):
    manifest = read_json(folder/"manifest.json")
    content = (folder/"scores.jsonl").read_text(encoding="utf-8")
    require(manifest["scores_sha256"] == fingerprint(content) and
            manifest["input_sha256"] == fingerprint(rows) and
            manifest["config"] == report["config"] and
            all(manifest[k] == report[k] for k in ("dataset_sha256", "versions_sha256")),
            "分数文件与输入报告不匹配")
    scores = [json.loads(line) for line in content.splitlines()]
    require(len(scores) == len(rows) == manifest["count"], "打分结果数量不符")
    for record, row in zip(scores, rows, strict=True):
        keys = [source_key(e) for e in record["scores"]]
        expected = [source_key(e) for e in row["rrf"]["ranking"]]
        require(record["id"] == row["id"] and len(keys) == len(set(keys)) and sorted(keys) == sorted(expected),
                "分数与固定的来源不一致")
    return scores


def evaluate(cases, rows, scores, docs, policy):
    from app.query_process.agent.nodes.node_rerank import select_evidence
    results = []
    for case, row, record in zip(cases, rows, scores, strict=True):
        require(case["split"] == "dev" and row["id"] == case["id"] == record["id"], "仅允许调参集")
        ranked = [{"doc": docs[source_key(e)], "score": e["score"]} for e in record["scores"]]
        selected = select_evidence(ranked, query=case["question"], item_names=case["item_names"], policy=policy)
        picked = [r["doc"] for r in selected]
        gold = {source_key(e) for e in case["evidence"]}
        results.append({"id": case["id"], "gold_count": len(gold), **score_stage(gold, picked, 5)})
    return results


def summarize(rows):
    positives = [r for r in rows if r["gold_count"]]
    negatives = [r for r in rows if not r["gold_count"]]
    return {"recall_at_5": avg([r["recall"] for r in positives]),
            "mrr_at_5": avg([r["rr"] for r in positives]),
            "all_evidence_at_5": avg([r["all_hit"] for r in positives]),
            "all_evidence_retained": avg([r["complete_retained"] for r in positives]),
            "mean_retained": avg([r["retained"] for r in rows]),
            "incomplete_ids": [r["id"] for r in positives if not r["all_hit"]],
            "negative_nonempty_rate": avg([int(r["retained"] > 0) for r in negatives]),
            "negative_nonempty_ids": [r["id"] for r in negatives if r["retained"]]}


def markdown(report):
    lines = ["# 第二阶段重排对照", "",
             f"使用 {report['cases']} 道开发题，{report['negative_count']} 道无答案题。"
             f"固定 p1-25x8 的候选、顺序和模型打分，共 {len(report['profiles'])} 组。",
             "配置名中的 floor 表示最低分，gap 表示相邻分差，min 表示保底数。"
             "保底数不会强留低于最低分的证据。", "",
             "| 配置 | Recall@5 | MRR@5 | 前五齐全率 | 平均保留 | 无答案非空率 | 前五未齐 | 非空负例 |",
             "|---|---:|---:|---:|---:|---:|---|---|"]
    for name, p in report["profiles"].items():
        missing = "、".join(p["incomplete_ids"]) or "无"
        negative = "、".join(p["negative_nonempty_ids"]) or "无"
        lines.append(f"| {name} | {p['recall_at_5']:.2%} | {p['mrr_at_5']:.4f} | "
                     f"{p['all_evidence_at_5']:.2%} | {p['mean_retained']:.3f} | "
                     f"{p['negative_nonempty_rate']:.2%} | {missing} | {negative} |")
    lines += ["", "仅比较证据筛选，不运行回答生成。详见[逐题结果](cases.jsonl)和[配置与汇总](report.json)。", ""]
    return "\n".join(lines)


def run(args):
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from kb.milvus_client import milvus_client
    from kb.milvus_versions import VersionRegistry
    started = time.monotonic()
    cases = load_cases("dev")
    report, rows = read_reference(args.reference, cases)
    scores = validate_scores(args.scores, report, rows)
    settings = load_search_settings()
    registry = VersionRegistry(settings)
    require(fingerprint(snapshot(registry)) == report["versions_sha256"], "发布版本变化")
    docs = read_documents(registry, milvus_client.get_client(settings), rows)
    require(fingerprint(snapshot(registry)) == report["versions_sha256"], "读回期间发布版本变化")
    dest = args.output/(datetime.now().strftime("%Y%m%d_%H%M%S_rerank_dev_")+uuid4().hex[:6])
    dest.mkdir(parents=True, exist_ok=False)
    print("[INFO] cases", len(cases), "output", dest, flush=True)
    profiles = {}
    with (dest/"cases.jsonl").open("x", encoding="utf-8") as stream:
        for i, (name, policy) in enumerate(strategies(), 1):
            results = evaluate(cases, rows, scores, docs, policy)
            if name == "p1-25x8":
                require(all(r["ranking"] == prev["rerank"]["ranking"]
                            for r, prev in zip(results, rows, strict=True)), "原始排序未复现")
            for r in results:
                print(json.dumps({"profile": name, **r}, ensure_ascii=False), file=stream)
            profiles[name] = dict(config=asdict(policy), **summarize(results))
            if i % 10 == 0:
                print("[OK] profiles", i, flush=True)
    result = {"cases": len(cases), "negative_count": sum(not c["evidence"] for c in cases),
              "reference": args.reference.name, "scores": args.scores.name, "profiles": profiles,
              "dataset_sha256": report["dataset_sha256"], "versions_sha256": report["versions_sha256"]}
    (dest/"summary.md").write_text(markdown(result), encoding="utf-8")
    (dest/"report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] completed {len(profiles)} profiles elapsed={time.monotonic()-started:.1f}s", flush=True)


def main():
    parser = argparse.ArgumentParser(description="固定第一阶段候选和打分，重放筛选规则")
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--scores", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT/"outputs"/"retrieval_eval")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    from kb.milvus_client import milvus_client
    try:
        run(args)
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
