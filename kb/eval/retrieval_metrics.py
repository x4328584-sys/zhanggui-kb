"""按题宏平均。无答案题独立统计，不能用未检出替代生成层拒答。"""
from math import ceil
from statistics import fmean

from .retrieval_data import require, source_key


def score_stage(gold, candidates, k):
    require(type(k) is int and k > 0, "K 必须是正整数")
    keys = [source_key(doc) for doc in candidates]
    require(len(keys) == len(set(keys)), "结果中有重复来源切片")
    ranks = [i for i, key in enumerate(keys, 1) if key in gold]
    found = sum(i <= k for i in ranks)
    result = {"retained": len(keys), "gold_ranks": ranks,
              "ranking": [{"item_name": name, "source_chunk_id": source} for name, source in keys]}
    if gold:
        result.update(recall=found/len(gold), precision=found/k,
                      rr=1/ranks[0] if found else 0.0, all_hit=int(found == len(gold)),
                      complete_retained=int(len(ranks) == len(gold)))
    return result


def measured(case, stages, timings, k):
    gold = {source_key(ref) for ref in case["evidence"]}
    scope = case["item_names"]
    row = {key: case[key] for key in ("id", "split", "group")}
    row.update(scope="catalog" if not scope else "single" if len(scope) == 1 else "multiple",
               gold_count=len(gold), milliseconds=timings)
    for stage in ("rrf", "rerank"):
        docs = stages[stage]
        require(not scope or all(d["item_name"] in scope for d in docs), "检索结果越过商品范围")
        row[stage] = score_stage(gold, docs, k)
    require({source_key(d) for d in stages["rerank"]} <= {source_key(d) for d in stages["rrf"]},
            "重排出现候选之外的切片")
    return row


def avg(values):
    return round(fmean(values), 6) if values else None


def latency(values):
    ordered = sorted(values)
    return {f"p{p}": round(ordered[ceil(len(ordered)*p/100)-1], 2) for p in (50, 95)}


def summary(rows):
    require(rows, "没有可汇总的结果")
    positives = [r for r in rows if r["gold_count"]]
    negatives = [r for r in rows if not r["gold_count"]]
    out = {"cases": len(rows), "answerable": len(positives), "unanswerable": len(negatives)}
    for stage in ("rrf", "rerank"):
        stats = {label: avg([r[stage][field] for r in positives])
                 for label, field in (("recall_at_k","recall"), ("precision_at_k","precision"),
                                      ("mrr_at_k","rr"), ("all_evidence_at_k","all_hit"),
                                      ("all_evidence_retained","complete_retained"))}
        stats.update(mean_retained=avg([r[stage]["retained"] for r in rows]),
                     negative_nonempty_rate=avg([int(r[stage]["retained"] > 0) for r in negatives]),
                     incomplete_ids=[r["id"] for r in positives if not r[stage]["all_hit"]],
                     incomplete_pool_ids=[r["id"] for r in positives if not r[stage]["complete_retained"]],
                     negative_nonempty_ids=[r["id"] for r in negatives if r[stage]["retained"]])
        out[stage] = stats
    out["latency_ms"] = {name: latency([r["milliseconds"][name] for r in rows])
                         for name in ("search", "rrf", "rerank", "total")}
    return out


def grouped(rows):
    return {field: {value: summary([r for r in rows if r[field] == value])
                    for value in sorted({r[field] for r in rows})}
            for field in ("split", "group", "scope")}
