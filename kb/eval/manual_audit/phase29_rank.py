"""跟踪冻结候选的单变量标题对照，仅使用本机备份与本机重排器。"""
from dataclasses import replace
import json
from time import monotonic
from unittest.mock import patch

from app.query_process.agent.nodes import node_rerank as rank
from app.query_process.tuning import PROFILES, use_query_profile
from kb.eval.manual_audit import phase29_diag as diag

OUT = diag.BASE / "p29_rank_20261219"
VIEWS = ("raw", "leaf", "path2")


def context(kept, query, items, index, gold):
    primary = diag.answer._select_primary_documents(dict(
        original_query=query, rewritten_query=query, reranked_docs=kept, item_names=items))
    final, _ = diag.diagnose(primary, index, gold)
    return dict(kept=[d["pk"] for d in kept], primary=[d["pk"] for d in primary],
                final=[d["pk"] for d in final])


def position(ordered, key):
    return ordered.index(key) + 1 if key in ordered else None


def first_cut(ranked, query, items, policy, pool):
    """复制筛选各判断的顺序，仅用于审计。输出选择必须与实际实现相同。"""
    narrowed = rank.constrain_local(ranked, query, items, policy)
    keys = [r["doc"]["pk"] for r in narrowed]
    eligible = [r for r in narrowed if r["score"] >= policy.min_relevance]
    stop = min(len(eligible), policy.local_cap)
    cliff = None
    for cut in range(policy.rerank_min, stop):
        gap = eligible[cut - 1]["score"] - eligible[cut]["score"]
        if gap + 1e-12 >= policy.score_drop:
            cliff, stop = gap, cut
            break
    trace = []
    for i, row in enumerate(ranked, 1):
        key = row["doc"]["pk"]
        pos = position(keys, key)
        if pos is None:
            reason = "constraint"
        elif row["score"] < policy.min_relevance:
            reason = "floor"
        elif pos <= stop:
            reason = "kept"
        elif pos > policy.local_cap:
            reason = "cap"
        else:
            reason = "score_drop"
        trace.append(dict(pk=key, pool_rank=position(pool, key), rank=i, constrained_rank=pos,
                          score=row["score"], reason=reason))
    return trace, dict(stop=stop, gap=cliff, eligible=len(eligible),
                       last_score=eligible[stop - 1]["score"] if stop else None)


def compare(pool, docs, query, items, gold, index, config):
    scorer = rank.score_pairs
    candidates = [docs[key] for key in pool]
    cache, result, raw, measured = {}, {}, [], []

    def cached(q, texts, cfg):
        if q != query.strip() or cfg != config:
            raise RuntimeError("重排参数不一致")
        if not raw:
            # 原组先按实际顺序和批次打分。其余视图复用完全相同的评分快照。
            raw.extend(texts)
            values = scorer(q, texts, cfg)
            cache.update(zip(texts, values, strict=True))
            measured.extend(values)
            return values
        if texts[len(pool):] != raw[len(pool):]:
            raise ValueError("表格窗口变化")
        missing = list(dict.fromkeys(t for t in texts if t not in cache))
        if missing:
            values = scorer(q, missing, cfg)
            cache.update(zip(missing, values, strict=True))
            measured.extend(values)
        return [cache[t] if t != raw[i] else measured[i] for i, t in enumerate(texts)]

    for view in VIEWS:
        name = "p29-" + view
        policy = PROFILES[name]
        if policy != replace(PROFILES["p27-manual"], heading_view=view):
            raise RuntimeError("非单变量实验配置")
        with use_query_profile(name), patch.object(rank, "score_pairs", side_effect=cached) as calls:
            ranked = rank.score_documents(query, candidates, config)
            calls.assert_called_once()
            inputs = calls.call_args.args[1]
            selected = rank.select_evidence(ranked, query=query, item_names=items, policy=policy)
            kept = [dict(r["doc"], score=r["score"], rerank_score=r["score"]) for r in selected]
            replay = context(kept, query, items, index, gold)
            trace, cut = first_cut(ranked, query, items, policy, pool)
            if replay["kept"] != [d["pk"] for d in trace if d["reason"] == "kept"]:
                raise ValueError("筛选归因与实际不符")
            for entry in trace:
                i = entry["pool_rank"] - 1
                key = entry["pk"]
                changed = inputs[i] != raw[i]
                entry.update(changed=changed, base_score=cache[inputs[i]] if changed else measured[i],
                             primary_rank=position(replay["primary"], key),
                             final_rank=position(replay["final"], key))
            result[view] = dict(**replay, trace=trace, cut=cut)
    result["scored"] = len(measured)
    result["windows"] = len(raw) - len(pool)
    return result


def write(name, data):
    OUT.mkdir(exist_ok=True, parents=True)
    path = OUT / (name + ".json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    tmp.replace(path)


def run():
    import torch
    start = monotonic()
    config = rank.load_reranker_config()
    if config.device != "cuda:0" or not torch.cuda.is_available():
        raise RuntimeError("实验需指定 CUDA 设备")
    before, frozen, src, docs, lookup, _ = diag.catalog()
    index = diag.make_index(docs.values())
    legacy = {x["id"]: x for x in diag.developer_cases()}
    rows = []
    for group, code, pool, ids, gold, prior, case in diag.records(src, lookup, frozen):
        if case:
            query, items = case["query"], [case["item"]]
        else:
            query, items = legacy[code]["question"], legacy[code]["item_names"]
        with use_query_profile("p27-manual"):
            hist = context([docs[k] for k in ids], query, items, index, gold)
        seven = sorted((gold - set(hist["final"])) & set(pool))
        values = compare(pool, docs, query, items, gold, index, config)
        rows.append(dict(group=group, code=code, pool=pool, gold=sorted(gold), history=hist,
                         seven=seven, **values))
        if len(rows) % 10 == 0:
            diag.info(f"rank cases={len(rows)}/94")
    if len(rows) != 94 or sum(len(r["seven"]) for r in rows) != 7 or diag.active() != before:
        raise ValueError("题集、金标或备份漂移")
    write("cases", rows)
    write("runtime", dict(model=config.model_path.__str__().split("\\")[-1].split("/")[-1],
          device=config.device, fp16=config.use_fp16, batch=config.batch_size,
          max_length=config.max_length, seconds=round(monotonic()-start,2),
          cuda_peak_mib=round(torch.cuda.max_memory_allocated()/2**20,2),
          scored=sum(r["scored"] for r in rows), windows=sum(r["windows"] for r in rows),
          snapshot=diag.fingerprint(frozen)))
    diag.info(f"rank complete={len(rows)} output={OUT.name}")


if __name__ == "__main__":
    diag.execute(run)
