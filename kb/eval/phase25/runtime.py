"""隔离进程内测量真实主图，不挂历史、长期记忆或 Web，不在服务进程中打补丁。"""
import argparse
import asyncio
from contextlib import contextmanager, ExitStack
from contextvars import ContextVar
from functools import wraps
import inspect
import os
import socket
import subprocess
import threading
import time
from unittest.mock import patch
from uuid import uuid4

from app.query_process.tuning import use_query_profile
from kb.query_process.context import QueryContext
from kb.eval.retrieval_metrics import latency
from .common import LAB, Catalog, developer_cases, save, require, log, execute

TRACE = ContextVar("eval_timers", default=None)
CLOCK = time.perf_counter


def timing(name, started, ended):
    row = TRACE.get()
    if row is not None:
        row.setdefault(name, []).append((started, ended))


def timed(fn, label):
    @wraps(fn)
    def sync(*args, **kwargs):
        start = CLOCK()
        try:
            return fn(*args, **kwargs)
        finally:
            timing(label, start, CLOCK())

    @wraps(fn)
    async def asynchronous(*args, **kwargs):
        start = CLOCK()
        try:
            return await fn(*args, **kwargs)
        finally:
            timing(label, start, CLOCK())
    return asynchronous if inspect.iscoroutinefunction(fn) else sync


class WaitLock:
    def __init__(self, lock):
        self.lock = lock

    def acquire(self,*args,**kwargs):
        t = CLOCK()
        ok = self.lock.acquire(*args,**kwargs)
        timing("lock_wait", t, CLOCK())
        return ok

    def release(self):
        return self.lock.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self,*ignored):
        self.release()


@contextmanager
def measured_graph():
    import kb.query_process.registry as registry
    import kb.import_process.bge_embeddings as bge
    from kb.query_process.main_graph import build_query_graph
    from app.lm import answer_utils as llm, reranker_utils as ranker
    from app.lm.gpu_gate import inference_lock
    previous = registry.get_query_node_registry()
    tracked = {k:timed(fn,k) for k,fn in previous.items()}
    lock = WaitLock(inference_lock)
    original = llm._DeltaBuffer.append
    async def append(buffer, text):
        if text:
            trace = TRACE.get()
            if trace is not None and "first_token" not in trace:
                timing("first_token", CLOCK(), CLOCK())
        return await original(buffer, text)
    with ExitStack() as stack:
        stack.enter_context(patch.object(registry,"get_query_node_registry",return_value=tracked))
        stack.enter_context(patch.object(bge,"_inference_lock",lock))
        stack.enter_context(patch.object(ranker,"_inference_lock",lock))
        stack.enter_context(patch.object(llm,"_read_answer_once",timed(llm._read_answer_once,"qwen")))
        stack.enter_context(patch.object(llm._DeltaBuffer,"append",append))
        yield build_query_graph()


def breakdown(trace, started, finished):
    values = {k:round(sum((b-a)*1000 for a,b in stamps),3) for k,stamps in trace.items()
              if k not in ("first_token","first_delta")}
    values["total"] = round((finished-started)*1000,3)
    branches = trace.get("node_search_embedding",[])+trace.get("node_search_embedding_hyde",[])
    if branches:
        values["branch_wall"] = round((max(b for a,b in branches)-min(a for a,b in branches))*1000,3)
    if "first_token" in trace and "qwen" in trace:
        first = trace["first_token"][0][0]
        # 意图识别和规划也可使用同一 HTTP 客户端。只取包含真实流式首字的那次调用。
        spans = [(a,b) for a,b in trace["qwen"] if a <= first <= b]
        require(len(spans) == 1, "流式首字无法定位")
        values["model_ttft"] = round((first-spans[0][0])*1000,3)
        values["answer_llm"] = round((spans[0][1]-spans[0][0])*1000,3)
    if "first_delta" in trace:
        values["user_first_delta"] = round((trace["first_delta"][0][0]-started)*1000,3)
    return values


async def ask(graph, question, profile):
    trace = {}
    async def emit(event,payload):
        if event=="delta" and payload.get("text") and "first_delta" not in trace:
            timing("first_delta",CLOCK(),CLOCK())
    context = QueryContext(emit=emit, history_store=None,defer_answer_persistence=True,allow_web_search=False)
    state = dict(task_id=uuid4().hex, session_id="offline_"+uuid4().hex, original_query=question,
                 original_question=question, chat_history=[], is_stream=True, query_execution_mode="live")
    token = TRACE.set(trace)
    try:
        with use_query_profile(profile):
            started = CLOCK()
            result = await asyncio.wait_for(graph.ainvoke(state,context=context), timeout=200)
            timings = breakdown(trace,started,CLOCK())
            require(result.get("answer","").strip() and not result.get("history_assistant_saved"),
                    "答案或历史约束异常")
            return result,timings
    finally:
        TRACE.reset(token)


def summarize(timings):
    result = {}
    for key in sorted(set().union(*(r.keys() for r in timings))):
        vals = [r[key] for r in timings if key in r]
        result[key] = dict(n=len(vals),**latency(vals))
    return result


def gpu_used():
    raw = subprocess.check_output(["nvidia-smi","--query-gpu=memory.used",
       "--format=csv,noheader,nounits","-i","0"], text=True, timeout=4,
       creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    return int(raw.strip())


def device_setup(device):
    import torch
    if device=="cuda":
        with socket.socket() as probe:
            probe.settimeout(.5)
            require(probe.connect_ex(("127.0.0.1",8000))!=0, "已有掌柜共享进程")
        require(torch.cuda.is_available(), "GPU 不可用")
    else:
        torch.set_num_threads(5)
    os.environ.update(BGE_M3_DEVICE=device, BGE_M3_USE_FP16=str(device=="cuda").lower(),
                      RERANKER_DEVICE=device, RERANKER_USE_FP16=str(device=="cuda").lower())


async def benchmark(device, profile):
    import torch
    from app.lm.reranker_utils import score_pairs,load_reranker_config
    from kb.import_process.bge_embeddings import encode_bge_texts
    device_setup(device)
    cat = Catalog()
    questions = {c["id"]:c["question"] for c in developer_cases()}
    codes = ["M01","P01","D03","L03","N02","L04","U01","X03","M06","D04"]
    out = dict(device=device,profile=profile,groups={})
    cuda = device=="cuda"
    if cuda:
        out.update(gpu=torch.cuda.get_device_name(),idle_mib=gpu_used())
    log("预热", device)
    encode_bge_texts(["设备预热"],cat.s)
    score_pairs("设备预热",["内部预热"],load_reranker_config())
    if cuda:
        out.update(steady_mib=gpu_used(), resident_mib=round(torch.cuda.memory_allocated()/2**20,2))
    with measured_graph() as graph:
        for concurrency in ([1,5,10] if cuda else [1]):
            if cuda:
                torch.cuda.reset_peak_memory_stats()
            samples = []
            stop = threading.Event()
            def sample():
                while not stop.is_set():
                    samples.append(gpu_used())
                    stop.wait(.25)
            if cuda:
                thread = threading.Thread(target=sample, daemon=True)
                thread.start()
            sem = asyncio.Semaphore(concurrency)
            timings = []
            async def turn(key):
                async with sem:
                    try:
                        result,stats = await ask(graph,questions[key],profile)
                        timings.append(dict(code=key, status=result["answer_status"],times=stats))
                    except Exception as error:
                        frames = __import__("traceback").extract_tb(error.__traceback__)
                        timings.append(dict(code=key,error=type(error).__name__,line=frames[-1].lineno))
                    log("主图并发",concurrency,"已完成",len(timings))
            start = CLOCK()
            try:
                await asyncio.gather(*(turn(k) for k in codes))
            finally:
                stop.set()
                if cuda:
                    thread.join(6)
            generated = [r["times"] for r in timings if r.get("status")=="generated"]
            group = dict(n=len(timings),errors=sum("error" in r for r in timings),generated=len(generated),
                         seconds=round(CLOCK()-start,2),generated_latency=summarize(generated),
                         all_latency=summarize([r["times"] for r in timings if "times" in r]),rows=timings)
            if cuda:
                group.update(board_peak_mib=max(samples),samples=len(samples),
                    allocated_peak_mib=round(torch.cuda.max_memory_allocated()/2**20,2),
                    reserved_peak_mib=round(torch.cuda.max_memory_reserved()/2**20,2))
            out["groups"][str(concurrency)] = group
            save(LAB/f"runtime_{device}.partial.json",out)
            require(generated and "model_ttft" in group["generated_latency"] and
                    "node_item_name_confirm" in group["generated_latency"],"缺少有效流式主图样本")
    cat.check()
    save(LAB/f"runtime_{device}.json",out)


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--device",choices=("cpu","cuda"),default="cpu")
    parser.add_argument("--profile",choices=("p25-50x8","p25-50x10","p25-subject"),default="p25-50x8")
    args = parser.parse_args()
    execute(lambda:asyncio.run(benchmark(args.device,args.profile)))
