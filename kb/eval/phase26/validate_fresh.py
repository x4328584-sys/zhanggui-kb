"""在共享 GPU 上跑一次新商品盲测，只保存配置级统计。"""
import asyncio

from app.query_process.dialogue.understanding import load_intent_config
from kb.eval.phase25.accept import measure_sources
from kb.eval.phase25.answers import judge
from kb.eval.phase25.common import (get, fingerprint, log, match_evidence, require,
                                    save, source_key, targets)
from kb.eval.phase25.runtime import ask
from kb.query_process.main_graph import build_query_graph
from .concurrency import stats
from .freeze_fresh import FRESH, LOCK, QUESTIONS
from .gpu_quality import summarize_rows


async def compare(graph, profile, cases, gold):
    rows = []
    gate = asyncio.Semaphore(3)

    async def turn(case):
        row = dict(positive=bool(case["evidence"]), status="error")
        try:
            result, timing = await ask(graph, case["question"], profile)
            row.update(status=result["answer_status"], delta=timing.get("user_first_delta"))
            if row["positive"]:
                row.update(measure_sources(case, result, gold))
            return row, result
        except Exception as exc:
            row["error"] = type(exc).__name__
            return row, None

    async def grade(case, row, result):
        if result is None or row["status"] == "needs_clarification":
            return
        async with gate:
            try:
                try:
                    rating = await judge(case, result)
                except ValueError:
                    if not result.get("context_chunks"):
                        raise
                    rating = await judge(case, result)
                row["rating"] = dict(positive=row["positive"], **rating)
            except Exception as exc:
                row["judge_error"] = type(exc).__name__

    for start in range(0, len(cases), 6):
        batch = cases[start:start+6]
        answers = await asyncio.gather(*(turn(c) for c in batch))
        await asyncio.gather(*(grade(c, r, a) for c, (r, a) in zip(batch, answers)))
        rows.extend(r for r, _ in answers)
        log("[gpu-check] 新商品盲测", profile, len(rows), "/", len(cases))
    return dict(**summarize_rows(rows), first_delta_ms=stats([
        r["delta"] for r in rows if r["status"] == "generated" and r.get("delta") is not None]))


async def evaluate_fresh(cat, directory):
    dest, partial = FRESH/"summary.json", FRESH/"summary.partial.json"
    require(not dest.exists(), "新商品盲测已结束，禁止重复选分")
    require(load_intent_config().temperature == 0, "意图温度须为零")
    lock, cases = get(LOCK), get(QUESTIONS)
    require(fingerprint(cases) == lock["digest"] and fingerprint(cat.versions) == lock["versions"]
            and len(cases) == 18 and len(targets(cases)) == 8
            and sum(bool(c["evidence"]) for c in cases) == 14
            and sum(len(c["evidence"]) == 2 for c in cases) == 2
            and lock["profiles"] == ["baseline", "p25-subject", "p26-subject"],
            "盲测清单或知识库版本不匹配")
    await asyncio.to_thread(cat.check)
    docs = await asyncio.to_thread(cat.documents, {source_key(e) for c in cases for e in c["evidence"]})
    require(match_evidence(cases, docs.values()) == 16, "盲测标准证据不完整")
    gold = {v["pk"]: k for k, v in docs.items()}
    report = get(partial) if partial.exists() else dict(manifest=fingerprint(lock), profiles={})
    require(report["manifest"] == fingerprint(lock), "断点与清单不符")
    graph = build_query_graph()
    for profile in lock["profiles"]:
        if profile in report["profiles"]:
            continue
        report["profiles"][profile] = await compare(graph, profile, cases, gold)
        await asyncio.to_thread(cat.check)
        save(partial, report)
    save(dest, report)
    save(directory/"fresh.json", report)
    log("[gpu-check] 新商品盲测完成", dest)
