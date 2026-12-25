"""同机对照默认线程池、事件循环、HyDE 和 TLS 初始化成本。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
import threading
from time import perf_counter
from unittest.mock import patch

from app.lm import answer_utils as llm
from app.query_process.dialogue.understanding import load_intent_config
from kb.eval.phase25.common import LAB, developer_cases, log, require, save
from kb.eval.phase25.runtime import ask, measured_graph, summarize
from kb.eval.retrieval_metrics import latency
from kb.query_process import registry
from kb.query_process.node_query_kg import node_query_kg
from kb.query_process.node_rrf import node_rrf
from kb.query_process.node_search_embedding_hyde import node_search_embedding_hyde


OUT = LAB.parent / "phase26_20261214"
CODES = ("M01","P01","D03","L03","N02","L04","U01","X03","M06","D04")


class PoolProbe(ThreadPoolExecutor):
    """记录实际 submit 到工作线程开始时间，不调整默认上限。"""

    def __init__(self):
        super().__init__(thread_name_prefix="probe")
        self.guard = threading.Lock()
        self.active = 0
        self.reset()

    def reset(self):
        with self.guard:
            self.delays = []
            self.peak = self.active

    def submit(self, fn, /, *args, **kwargs):
        start = perf_counter()

        def work():
            wait = (perf_counter()-start)*1000
            with self.guard:
                self.delays.append(wait)
                self.active += 1
                self.peak = max(self.peak, self.active)
            try:
                return fn(*args, **kwargs)
            finally:
                with self.guard:
                    self.active -= 1
        return super().submit(work)


async def heartbeat(delays):
    while True:
        before = perf_counter()
        await asyncio.sleep(.01)
        delays.append(max(0, (perf_counter()-before-.01)*1000))


def stats(delays):
    return dict(n=len(delays), maximum=round(max(delays,default=0),2),
                **(latency(delays) if delays else {}))


def residual(t):
    if "branch_wall" not in t or "node_execute_query_plan" in t:
        return None
    return round(t["total"]-sum(t.get(k,0) for k in (
        "node_item_name_confirm","node_query_plan","branch_wall",
        "node_rrf","node_rerank","node_answer_output")),3)


async def uncached_tls():
    # HTTPX 默认校验行为，每个客户端重新读取本机 CA。
    return True


async def trial(mode, pool, questions):
    nodes = registry.get_query_node_registry()
    if mode == "sync":
        nodes.update(node_search_embedding_hyde=node_search_embedding_hyde,
                     node_query_kg=node_query_kg, node_rrf=node_rrf)
    rows = {}
    delays = []
    pool.reset()
    with ExitStack() as stack:
        stack.enter_context(patch.object(registry,"get_query_node_registry",return_value=nodes))
        if mode != "cached":
            stack.enter_context(patch.object(llm,"model_tls",uncached_tls))
        graph = stack.enter_context(measured_graph())

        async def run(key):
            try:
                result,times = await ask(graph,questions[key],"p25-subject")
                hyde = result.get("retrieval_results",{}).get("hyde_vector",{})
                rows[key] = dict(status=result["answer_status"],hyde=hyde.get("status"),
                                 residual=residual(times),times=times)
            except Exception as exc:
                rows[key] = dict(error=type(exc).__name__)

        beat = asyncio.create_task(heartbeat(delays))
        await asyncio.sleep(0)
        start = perf_counter()
        try:
            await asyncio.gather(*(run(k) for k in CODES))
            seconds = round(perf_counter()-start,3)
            await asyncio.sleep(.02)
        finally:
            beat.cancel()
            await asyncio.gather(beat,return_exceptions=True)
    timings = [r["times"] for r in rows.values() if r.get("status")=="generated"]
    return dict(seconds=seconds, generated=len(timings),
                errors=sum("error" in r for r in rows.values()),
                hyde_failures=sum(r.get("hyde")=="failed" for r in rows.values()),
                threads=pool.peak, queue_ms=stats(pool.delays), loop_lag_ms=stats(delays),
                latency=summarize(timings),rows=rows)


async def compare(pool, path):
    t = load_intent_config().temperature
    require(t==0, "意图温度必须为零")
    questions = {c["id"]:c["question"] for c in developer_cases() if c["id"] in CODES}
    require(len(questions)==len(CODES), "开发题不全")
    out = dict(cpu=os.cpu_count(),workers=pool._max_workers,profile="p25-subject",temperature=t,
               concurrency=10,groups={})
    await llm.model_tls()
    for mode in ("sync","async","cached"):
        log("并发对照开始",mode)
        g = out["groups"][mode] = await trial(mode,pool,questions)
        log("并发对照结束",mode,"生成",g["generated"],"异常",g["errors"],"池峰值",g["threads"],
            "最长排队毫秒",g["queue_ms"]["maximum"],"事件循环最大延迟毫秒",g["loop_lag_ms"]["maximum"])
        save(path.with_suffix(".partial.json"),out)
    keys = [k for k in CODES if all(g["rows"][k].get("status")=="generated"
            and g["rows"][k].get("residual") is not None for g in out["groups"].values())]
    require(len(keys)>0,"无可对照单问题")
    for g in out["groups"].values():
        selected = [g["rows"][k] for k in keys]
        g["paired"] = dict(n=len(keys),latency=summarize([v["times"] for v in selected]),
                           residual=stats([v["residual"] for v in selected]))
    save(path,out)
    return out
