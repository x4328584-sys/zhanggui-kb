"""P31/P32 固定池差分。用历史原文模型分、同一组候选，同时复核一次真实图表轨迹。"""
import argparse
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app.query_process import manual_context, numbered_table
from app.query_process.tuning import PROFILES, use_query_profile
from kb.eval.phase25.common import get, save
from .catalog import execute, fingerprint, info
from .phase29_rank import diag, rank, OUT as POOL
from .phase32_trace import OUT, SEAL


def replay(profile, query, items, pool, docs, scores, index):
    """只替换分数读取和邻片读取，筛选走业务节点，不允许缺少分数时静默跳过。"""
    missing = []

    def fixed(q, candidates):
        ranked = []
        for doc in candidates:
            pk = doc["pk"]
            if pk not in scores:
                missing.append(pk)
                raise ValueError("unscored document")
            ranked.append(dict(doc=doc, score=scores[pk]))
        return sorted(ranked, key=lambda r: -r["score"])

    state = dict(original_query=query, rewritten_query=query, item_names=items,
                 rrf_chunks=[docs[pk] for pk in pool])
    with use_query_profile(profile), patch.object(rank, "score_documents", fixed), patch.object(
            manual_context, "_fetch", side_effect=lambda wanted: diag.local_fetch(index, wanted)) as fetch:
        updates = rank.node_rerank(state)
        context = diag.answer.select_answer_documents(dict(state, **updates))
    if missing or len(context) > 5 or fetch.call_count > 1:
        raise ValueError("incomplete scoring or exceeded budget")
    return dict(pks=[d["pk"] for d in context], reads=fetch.call_count,
                chars=sum(len(d["text"]) for d in context))


def trace_check(data, docs, index):
    suite = get(Path(__file__).with_name("phase29_blind.json"))
    if data["seal"] != SEAL or fingerprint(suite) != SEAL:
        raise ValueError("sealed input changed")
    case = next(c for c in suite["cases"] if c["id"] == data["case"])
    by_index = {d["metadata"]["index"]: pk for pk, d in docs.items()
                if d["import_version"] == case["gold"][0]["version"]}
    scores = {by_index[d["index"]]: d["score"] for c in data["calls"] for d in c["stats"]}
    pool = [by_index[i] for i in data["row"]["rrf_chunks"]]
    gold = {g["pk"] for g in case["gold"]}
    rows = {}
    for name in ("p31-scope", "p32-retrieval"):
        view = replay(name, case["query"], case["items"], pool, docs, scores, index)
        rows[name] = dict(indices=[docs[pk]["metadata"]["index"] for pk in view["pks"]],
                          complete=gold.issubset(view["pks"]), reads=view["reads"], chars=view["chars"])
    if rows["p32-retrieval"]["indices"] != data["row"]["context_chunks"]:
        raise ValueError("selection differs from trace")
    return rows


def run(sample):
    base, new = "p31-scope", "p32-retrieval"
    if replace(PROFILES[base], retrieval32=True) != PROFILES[new]:
        raise ValueError("not a single-variable comparison")
    before, frozen, src, docs, lookup, _ = diag.catalog()
    index = diag.make_index(docs.values())
    old = get(POOL/"cases.json")
    if fingerprint(frozen) != get(POOL/"runtime.json")["snapshot"]:
        raise ValueError("catalog drift")
    legacy = {c["id"]: c for c in diag.developer_cases()}
    rows = []
    for saved, record in zip(old, diag.records(src, lookup, frozen), strict=True):
        group, code, pool, _, gold, _, case = record
        if (group, code, pool, sorted(gold)) != (saved["group"], saved["code"], saved["pool"], saved["gold"]):
            raise ValueError("frozen pool mismatch")
        query, items = ((case["query"], [case["item"]]) if case
                        else (legacy[code]["question"], legacy[code]["item_names"]))
        scores = {d["pk"]: d["base_score"] for d in saved["raw"]["trace"]}
        if set(scores) != set(pool):
            raise ValueError("missing scores")
        row = dict(group=group, code=code, gold=sorted(gold), numbered=bool(numbered_table.requested_number(query)))
        for name in (base, new):
            row[name] = replay(name, query, items, pool, docs, scores, index)
        rows.append(row)
        if len(rows) % 20 == 0:
            info(f"replay {len(rows)}/94")
    if len(rows) != 94 or diag.active() != before:
        raise ValueError("catalog drift")
    summary = dict(n=len(rows), positive=sum(bool(r["gold"]) for r in rows),
                   numbered=sum(r["numbered"] for r in rows),
                   changed=sum(r[base]["pks"] != r[new]["pks"] for r in rows))
    for name in (base, new):
        summary[name] = dict(complete=sum(bool(r["gold"]) and set(r["gold"]) <= set(r[name]["pks"]) for r in rows),
                             sources=sum(len(set(r["gold"]) & set(r[name]["pks"])) for r in rows),
                             negative_nonempty=sum(not r["gold"] and bool(r[name]["pks"]) for r in rows),
                             docs=sum(len(r[name]["pks"]) for r in rows),
                             reads=sum(r[name]["reads"] for r in rows))
    trace = trace_check(get(sample), docs, index)
    path = OUT/("fixed_" + datetime.now().strftime("%H%M%S_%f") + ".json")
    save(path, dict(pool=fingerprint(old), score="raw.base_score", trace_input=sample.name,
                    single_trace=trace, summary=summary, rows=rows))
    info(f"{path.name} {summary}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--trace", type=Path, required=True)
    args = cli.parse_args()
    execute(lambda: run(args.trace))
