"""P32 开发回归，分别运行 20 题问答、32 题路由和连续会话。仅保存数字与状态。"""
import argparse
import asyncio
from datetime import datetime
import os
from pathlib import Path
import secrets
from time import monotonic

from .catalog import ROOT, active, execute, fingerprint, info
from .gpu_preview import Trial, run_one
from .phase28_run import blind_grade, totals
from .phase29_blind import load_suite, assess
from .phase30_holdout import digest, read, OUT as HIST, QUESTIONS
from .phase30_independent import ask, cards_for, exclusive, model_config
from .phase30_judge import grade
from .phase31_regression import topic_counts, source_targets
from app.query_process.tuning import PROFILES

OUT = ROOT / "outputs/retrieval_eval/p32_quality_20261219"
ARMS = ("p31-scope", "p32-combined")


def stamp():
    paths = [p for folder in ("app", "kb/query_process", "kb/web")
             for p in (ROOT/folder).rglob("*.py")]
    paths.extend([ROOT/"kb/history.py", ROOT/"state.py", QUESTIONS,
                  *(Path(__file__).with_name(name+".py") for name in
                    ("phase32_integration", "phase32_conversation", "phase29_blind", "phase28_blind",
                     "phase30_independent", "phase30_judge", "phase31_regression"))])
    return fingerprint({str(p.relative_to(ROOT).as_posix()): digest(p) for p in paths})


async def quality(graph):
    _, cases, sources = load_suite()
    by_arm = {a:[] for a in ARMS}

    async def test(i, arm):
        case = cases[i]
        trial = Trial(None, dict(scope=secrets.token_hex(32)), arm, False)
        row = await run_one(graph, arm, trial, i, case["query"], set(case["items"]), 4,
                           score_result=lambda r: blind_grade(assess,case,r,sources))
        if "error" in row:
            info(f"run failed {row['error']} at {row['locations']}")
            raise RuntimeError("incomplete test")
        row["positive"] = bool(case["gold"])
        return row

    for i in range(0,len(cases),4):
        for arm in (ARMS if i%8==0 else ARMS[::-1]):
            batch = await asyncio.gather(*(test(j,arm) for j in range(i,i+4)))
            by_arm[arm].extend(batch)
            info(f"QA runs={sum(map(len,by_arm.values()))}/40")
    report = {}
    for arm, rows in by_arm.items():
        data = totals(rows,set())
        data.pop("paired")
        results = [{k:r.get(k) for k in ("code","positive","complete","key_phrases","strict",
                    "all_sources_cited","gap_without_value","wrong","asked","hyde","question","documents",
                    "first_visible_ms","total_ms","source_valid","invalid_marker","forbidden_value")} for r in rows]
        report[arm] = dict(summary=data, cases=results)
    before, after = by_arm.values()
    for name,test in (("gains",lambda a,b:not a and b),("losses",lambda a,b:a and not b)):
        report[name] = [a["code"] for a,b in zip(before,after,strict=True)
                        if test(a.get("strict",a.get("gap_without_value")),b.get("strict",b.get("gap_without_value")))]
    return report


async def routing(graph):
    cases = read(QUESTIONS)["cases"]
    cards = cards_for(cases)
    targets = source_targets(cases,{n:(v,p) for v,n,p in active()})
    rows = {a:{} for a in ARMS}

    async def measure(arm,i):
        c = cases[i]
        out, calls = await ask(graph,arm,c["query"])
        score = grade(c,out,calls,cards)
        score["calls"] = len(calls)
        score["branch_failed"] = any(d["status"] != "complete" for d in
                                     (out.get("subquery_results") or {}).values())
        if c["kind"]=="series":
            score.update(topic_counts(out,targets[i]))
        rows[arm][i] = score

    for i in range(0,len(cases),4):
        for arm in (ARMS if i%8==0 else ARMS[::-1]):
            await asyncio.gather(*(measure(arm,j) for j in range(i,i+4)))
            info(f"routing runs={sum(map(len,rows.values()))}/64")
    report = {}
    for group in ("primary","extended","control"):
        ids = [i for i,c in enumerate(cases) if c["group"]==group]
        section = report[group] = {}
        for arm in ARMS:
            section[arm] = {k:sum(rows[arm][i][k] for i in ids)
                            for k in ("ok","wrong","bad_refs","memory","branch_failed","fallback")}
            for kind in sorted({cases[i]["kind"] for i in ids}):
                data = [rows[arm][i] for i in ids if cases[i]["kind"]==kind]
                fields = ["ok","asked","covered","split","calls"]
                if kind=="series":
                    fields.extend(["context_hits","source_hits","both_hit","topic_cited"])
                section[arm][kind] = dict(n=len(data),**{k:sum(r[k] for r in data) for k in fields})
        a,b = ARMS
        section["gains"] = sum(not rows[a][i]["ok"] and rows[b][i]["ok"] for i in ids)
        section["losses"] = sum(rows[a][i]["ok"] and not rows[b][i]["ok"] for i in ids)
    return report


async def run(suite):
    import torch
    from kb.milvus_client import milvus_client
    from kb.query_process.main_graph import build_query_graph
    if torch.cuda.mem_get_info()[0]<3000*2**20:
        raise RuntimeError("GPU headroom")
    start = monotonic()
    versions = active()
    seal = read(HIST/"seal.json")
    config = model_config()
    if (len(versions)!=seal["active"] or digest(QUESTIONS)!=seal["question_file"]
            or config != seal["config"] or not all(a in PROFILES for a in ARMS)):
        raise ValueError("configuration drift")
    code = stamp()
    info(f"{suite} begin")
    try:
        graph = build_query_graph()
        if suite=="conversation":
            from .phase32_conversation import exercise
            result = await exercise(graph)
        elif suite=="quality":
            result = await quality(graph)
        else:
            result = await routing(graph)
        if versions!=active() or model_config()!=config:
            raise ValueError("environment drift")
        stable = code==stamp()
        report = dict(suite=suite, regression=True, config=config, app=code, stable=stable,
                      seconds=round(monotonic()-start,2), results=result)
        OUT.mkdir(parents=True,exist_ok=True)
        path = OUT / (suite+"_"+datetime.now().strftime("%H%M%S_%f")+".json")
        exclusive(path, report)
        info(f"complete {path.name} stable={stable}")
        if not stable:
            raise ValueError("business files changed during measurement")
    finally:
        milvus_client.close()


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("suite",choices=("quality","routing","conversation"))
    args = cli.parse_args()
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2", ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0")
    asyncio.run(run(args.suite))


if __name__ == "__main__":
    execute(main)
