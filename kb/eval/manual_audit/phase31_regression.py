"""P30 已揭晓题的同题回归。只记录汇总，不触碰旧盲测的封存标记。"""
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime
import os
from pathlib import Path
from time import monotonic

from .catalog import ROOT, active, backup, execute, fingerprint, info, manifest
from .phase30_holdout import COUNTS, OUT as OLD, QUESTIONS, digest, read, AUDIT
from .phase30_independent import ask, cards_for, exclusive, model_config
from .phase30_judge import grade
from app.query_process.citation_check import indices
from app.query_process.tuning import PROFILES

OUT = ROOT / "outputs/retrieval_eval/p31_scope_20261219"
ARMS = ("p30-scope", "p31-scope")
# 只给评分器使用。两道同册操作题分别要求换粉操作片、出纸托盘清障片，排除目录及进纸托盘。
TARGETS = {28: ("2f66013369ec7b6768d5869b", ("墨粉盒", "摇晃")),
           29: ("89535611563eabffbe92814c", ("出纸口", "卡纸", "拉出"))}


def source_targets(cases, versions):
    found = {}
    for i, (chunk_id, terms) in TARGETS.items():
        name, = cases[i]["items"]
        version, path = versions[name]
        target, = [d for d in backup(path) if d["source_chunk_id"] == chunk_id]
        if target["import_version"] != version or not all(t in target["content"] for t in terms):
            raise ValueError("invalid source anchors")
        found[i] = target
    return found


def topic_counts(result, target):
    """校验分支取回以及合并后实际交给模型的证据，重复合并不得虚增子题覆盖。"""
    def matches(d):
        return (all(d.get(k) == target[k] for k in ("pk", "item_name", "source_chunk_id", "import_version"))
                and not d.get("context_truncated")
                and (d.get("text") or "").strip() == target["content"].strip())

    branches = result.get("subquery_results") or {}
    hit = {sid for sid in ("q1", "q2") if branches.get(sid, {}).get("status") == "complete"
           and any(matches(d) for d in branches[sid]["docs"])}
    docs = result.get("context_chunks") or []
    kept = set()
    cited = False
    refs = indices(result.get("answer", ""))
    for n, doc in enumerate(docs, 1):
        if matches(doc):
            kept.update(doc.get("covered_subquery_ids") or [])
            cited |= n in refs
    return dict(source_hits=len(hit), context_hits=len(hit & kept),
                both_hit=len(hit & kept) == 2, topic_cited=cited)


def snapshot():
    files = [ROOT / f for f in read(OLD / "frozen_app.json")]
    files += [ROOT / "app/query_process/dialogue/scope_intent.py", Path(__file__), QUESTIONS,
              *(Path(__file__).with_name("phase30_"+s+".py") for s in ("independent","judge","holdout"))]
    return fingerprint({f.relative_to(ROOT).as_posix(): digest(f) for f in files})


def check_inputs():
    seal = read(OLD / "seal.json")
    if (read(OLD / "result.json")["stamp"] != seal["stamp"]
            or digest(QUESTIONS) != seal["question_file"] or model_config() != seal["config"]
            or replace(PROFILES[ARMS[0]], refine_scope=True) != PROFILES[ARMS[1]]):
        raise ValueError("changed corpus, settings or comparison")
    cases = read(QUESTIONS)["cases"]
    before = active()
    versions = {n:(v,p) for v,n,p in before}
    manifests = read(AUDIT / "summary.json")["manifests"]
    if (len(before) != len(versions) or len(versions) != seal["active"]
            or fingerprint(manifests) != seal["snapshot"]
            or any(manifest(backup(p)) != manifests[v] for v,n,p in before)):
        raise ValueError("source drift")
    return cases, before, source_targets(cases, versions), seal


def summarize(cases, rows):
    groups = {}
    for group, counts in COUNTS.items():
        ids = [i for i,c in enumerate(cases) if c["group"] == group]
        if Counter(cases[i]["kind"] for i in ids) != counts:
            raise ValueError("invalid cohort")
        g = groups[group] = {}
        for arm in ARMS:
            data = [rows[arm][i] for i in ids]
            stats = g[arm] = {k:sum(bool(r[k]) for r in data)
                              for k in ("ok","wrong","bad_refs","memory","fallback","failed_branch")}
            for kind in counts:
                sub = [rows[arm][i] for i in ids if cases[i]["kind"] == kind]
                fields = ["ok","asked","covered","split","searches"]
                if kind == "series":
                    fields += ["source_hits","context_hits","both_hit","topic_cited"]
                stats[kind] = {k:sum(int(r[k]) for r in sub) for k in fields}
        a, b = ARMS
        g["gains"] = sum(not rows[a][i]["ok"] and rows[b][i]["ok"] for i in ids)
        g["losses"] = sum(rows[a][i]["ok"] and not rows[b][i]["ok"] for i in ids)
    return groups


async def run():
    import torch
    from kb.milvus_client import milvus_client
    from kb.query_process.main_graph import build_query_graph
    if torch.cuda.mem_get_info()[0] < 3000 * 2**20:
        raise RuntimeError("GPU headroom")
    started = monotonic()
    stamp = snapshot()
    info("checking corpus and settings")
    cases, before, targets, seal = check_inputs()
    graph = build_query_graph()
    cards = cards_for(cases)
    rows = {p:{} for p in ARMS}

    async def measure(arm, i):
        case = cases[i]
        out, calls = await ask(graph, arm, case["query"])
        row = grade(case, out, calls, cards)
        row["searches"] = len(calls)
        row["failed_branch"] = any(r["status"] != "complete"
                                    for r in (out.get("subquery_results") or {}).values())
        if case["kind"] == "series":
            row.update(topic_counts(out, targets[i]))
        rows[arm][i] = row

    try:
        for start in range(0, len(cases), 4):
            for arm in (ARMS if start % 8 == 0 else ARMS[::-1]):
                await asyncio.gather(*(measure(arm,i) for i in range(start,start+4)))
                info(f"runs={sum(map(len,rows.values()))}/64")
        if active() != before or snapshot() != stamp or model_config() != seal["config"]:
            raise ValueError("drift during run")
        result = summarize(cases, rows)
        OUT.mkdir(exist_ok=True, parents=True)
        dest = OUT / ("regression_" + datetime.now().strftime("%H%M%S_%f") + ".json")
        exclusive(dest, dict(regression_only=True, source=seal["question_file"], snapshot=seal["snapshot"],
                            config=seal["config"], code=stamp, calls=64, groups=result,
                            seconds=round(monotonic()-started,2)))
        info(f"aggregate saved {dest.name}")
    finally:
        milvus_client.close()


def main():
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2", ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0")
    asyncio.run(run())


if __name__ == "__main__":
    execute(main)
