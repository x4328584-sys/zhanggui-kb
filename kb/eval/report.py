"""评测数据与报告。均分保留有效样本数，跨轮差值只比较双方均有分数的题。"""
import csv
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import fmean

from workflow_logging import logger, log_step

METRICS = ("faithfulness", "answer_relevancy", "context_precision", "context_recall", "answer_correctness")


def fingerprint(value) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@log_step
def step_2_load_test_samples_from_csv(path: Path, limit: int | None = None) -> list[dict]:
    if limit is not None and limit < 1:
        raise ValueError("limit 必须为正整数")
    samples, seen = [], set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if reader.fieldnames != ["question", "answer"]:
            raise ValueError("CSV 表头必须为 question,answer")
        for row in reader:
            question, reference = (row.get(key, "") or "" for key in ("question", "answer"))
            question, reference = question.strip(), reference.strip()
            if not question or not reference or None in row or question in seen:
                raise ValueError(f"CSV 字段缺失、溢出或问题重复，行 {reader.line_num}")
            seen.add(question)
            samples.append({"question": question, "ground_truth": reference})
    if not samples:
        raise ValueError("没有评测样本")
    logger.info("[eval_csv] 读取=%d | 本轮=%d", len(samples), len(samples[:limit]))
    return samples[:limit]


def validate_outputs(outputs, count):
    if not isinstance(outputs, dict):
        raise ValueError("缓存格式无效")
    for key in ("answer", "contexts", "answer_status"):
        if not isinstance(outputs.get(key), list) or len(outputs[key]) != count:
            raise ValueError("推理输出行数与题集不符")
    for ans, docs, status in zip(outputs["answer"], outputs["contexts"], outputs["answer_status"], strict=True):
        if not (isinstance(ans, str) and isinstance(status, str) and status.strip()
                and isinstance(docs, list) and all(isinstance(text, str) and text.strip() for text in docs)):
            raise ValueError("推理输出字段无效")


def save_json(path, data):
    part = path.with_suffix(path.suffix + ".part")
    try:
        part.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        part.replace(path)
    finally:
        part.unlink(missing_ok=True)


def load_cache(path, identity, count):
    cache = json.loads(path.read_text(encoding="utf-8"))
    if cache.get("identity") != identity or cache.get("format_version") != 1:
        raise ValueError("缓存题集、顺序或检索配置不同")
    validate_outputs(cache["pipeline"], count)
    return cache["pipeline"]


def write_csv(path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def score_value(value):
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def review_reasons(status, scores, threshold):
    reasons = []
    if status != "generated":
        reasons.append("需检查回答状态")
    if any(v is None for v in scores.values()):
        reasons.append("指标缺失")
    if any(scores[k] is not None and scores[k] < threshold for k in ("context_precision", "context_recall")):
        reasons.append("检查召回及截断")
    if scores["faithfulness"] is not None and scores["faithfulness"] < threshold:
        reasons.append("检查证据噪声及未支持结论")
    if scores["answer_relevancy"] is not None and scores["answer_relevancy"] < threshold:
        reasons.append("检查问题改写及答题范围")
    if scores["answer_correctness"] is not None and scores["answer_correctness"] < threshold:
        if all(scores[k] is not None and scores[k] > 0.85 for k in METRICS[:-1]):
            reasons.append("检查提示词与答案漏项")
        else:
            reasons.append("复核答案与参考答案")
    return reasons


@log_step
def step_6_export_results_and_bad_cases(samples, outputs, score_rows, directory, threshold, run):
    validate_outputs(outputs, len(samples))
    rows, bad_cases, scores_by_question = [], [], []
    for i, (sample, raw) in enumerate(zip(samples, score_rows, strict=True)):
        scores = {key: score_value(raw[key]) for key in METRICS}
        scores_by_question.append(scores)
        status = outputs["answer_status"][i]
        reasons = review_reasons(status, scores, threshold)
        row = {**sample, "answer": outputs["answer"][i], "answer_status": status,
               "contexts": json.dumps(outputs["contexts"][i], ensure_ascii=False),
               **scores, "review": "；".join(reasons)}
        rows.append(row)
        if reasons:
            bad_cases.append(row)
    valid = {k: [s[k] for s in scores_by_question if s[k] is not None] for k in METRICS}
    means = {k: fmean(values) if values else None for k, values in valid.items()}
    columns = ["question", "ground_truth", "answer", "contexts", "answer_status", *METRICS, "review"]
    write_csv(directory / "eval_results.csv", columns, [*rows, {"question": "平均值", **means}])
    write_csv(directory / "bad_cases.csv", columns, bad_cases)
    summary = {**run, "samples": len(samples), "bad_cases": len(bad_cases), "means": means,
               "valid_counts": {k: len(v) for k, v in valid.items()}, "threshold": threshold,
               "answer_statuses": dict(Counter(outputs["answer_status"])), "scores": scores_by_question}
    save_json(directory / "summary.json", summary)
    logger.info("[eval_export] 样本=%d | Bad Cases=%d | 有效计数=%s | 均分=%s | 目录=%s",
                len(samples), len(bad_cases), summary["valid_counts"], means, directory)
    return summary


@log_step
def compare_runs(previous, current, directory):
    for key in ("dataset_sha256", "local_only", "judge_signature"):
        if previous[key] != current[key]:
            raise ValueError("轮次的题集、检索来源模式或裁判配置不同")
    comparison = {}
    for metric in METRICS:
        pairs = [(old[metric], new[metric]) for old, new in zip(previous["scores"], current["scores"], strict=True)
                 if old[metric] is not None and new[metric] is not None]
        comparison[metric] = {"paired_count": len(pairs),
                              "previous": fmean(a for a, _ in pairs) if pairs else None,
                              "current": fmean(b for _, b in pairs) if pairs else None,
                              "delta": fmean(b - a for a, b in pairs) if pairs else None}
    save_json(directory / "comparison.json", {"from_profile": previous["profile"],
              "to_profile": current["profile"], "metrics": comparison})
    return comparison
