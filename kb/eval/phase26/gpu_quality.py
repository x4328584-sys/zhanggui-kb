"""真实 Milvus 模式下比较 50 道开发题，输出只含题号、计时和判定。"""
import asyncio
from collections import Counter
from time import perf_counter

from app.query_process.dialogue.understanding import load_intent_config
from kb.eval.phase25.accept import measure_sources
from kb.eval.phase25.answers import judge, aggregate
from kb.eval.phase25.common import developer_cases, log, save, require, source_key, match_evidence
from kb.eval.phase25.runtime import ask, summarize
from kb.query_process.main_graph import build_query_graph
from .concurrency import CODES, stats, heartbeat


def summarize_rows(rows):
    positive = [r for r in rows if r["positive"]]
    judged = [r["rating"] for r in rows if "rating" in r]
    return dict(total=len(rows),positive=len(positive),statuses=dict(Counter(r["status"] for r in rows)),
                failures=sum("error" in r for r in rows),judge_errors=sum("judge_error" in r for r in rows),
                complete=sum(r.get("complete",0) for r in positive),
                confirmed=sum(r.get("confirmed",0) for r in positive),
                negative_success=sum(not v["positive"] and v["abstain"] and not v["unsupported"] for v in judged),
                supported=sum(v["positive"] and v["complete"] and v["citations"] and not v["unsupported"] for v in judged),
                unsupported=sum(v["unsupported"] for v in judged),quality=aggregate(judged))


async def evaluate(cat,directory):
    import torch
    require(load_intent_config().temperature==0,"意图温度须为零")
    dev = developer_cases()
    docs = await asyncio.to_thread(cat.documents,{source_key(r) for c in dev for r in c["evidence"]})
    match_evidence(dev,docs.values())
    gold_map = {v["pk"]:k for k,v in docs.items()}
    ordered = sorted(dev,key=lambda c: 0 if c["id"] in CODES else 1)
    require(len(dev)==50 and {c["id"] for c in ordered[:10]}==set(CODES),"开发集不完整")
    graph = build_query_graph()
    out = {}
    for profile in ("baseline","p26-subject","p25-subject"):
        rows = []
        group = out[profile] = dict(rows=rows)
        log("[gpu-check] 主图开发题对照",profile)
        torch.cuda.reset_peak_memory_stats()
        async def turn(case):
            row = dict(id=case["id"],positive=bool(case["evidence"]),status="error")
            try:
                result,times = await ask(graph,case["question"],profile)
                row.update(status=result["answer_status"],times=times)
                if row["positive"]:
                    row.update(measure_sources(case,result,gold_map))
                return row,result
            except Exception as e:
                row.update(error=type(e).__name__)
                return row,None

        gate = asyncio.Semaphore(3)
        async def rate(case,row,result):
            if result is None or row["status"]=="needs_clarification":
                return
            try:
                async with gate:
                    row["rating"] = dict(positive=row["positive"],**await judge(case,result))
            except Exception as e:
                row["judge_error"]=type(e).__name__

        for start in range(0,len(dev),10):
            batch=ordered[start:start+10]
            lags=[]
            beat=asyncio.create_task(heartbeat(lags))
            await asyncio.sleep(0)
            t=perf_counter()
            try:
                returned=await asyncio.gather(*(turn(c) for c in batch))
                elapsed=perf_counter()-t
            finally:
                beat.cancel()
                await asyncio.gather(beat,return_exceptions=True)
            if start==0:
                group["ten"]=dict(elapsed=round(elapsed,3),loop_lag_ms=stats(lags),
                       generated_ms=summarize([r["times"] for r,_ in returned if r["status"]=="generated"]))
            rows.extend(row for row,_ in returned)
            await asyncio.gather(*(rate(c,r,result) for c,(r,result) in zip(batch,returned)))
            group["summary"]=summarize_rows(rows)
            group["allocated_peak_mib"]=round(torch.cuda.max_memory_allocated()/2**20,2)
            save(directory/"quality.partial.json",out)
            log("[gpu-check] 主图进度",profile,len(rows),"异常",group["summary"]["failures"])
        await asyncio.to_thread(cat.check)
    save(directory/"quality.json",out)
