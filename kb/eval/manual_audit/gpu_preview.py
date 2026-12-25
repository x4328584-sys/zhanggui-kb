"""一次性本机试用验收。复用服务进程的模型，不注册额外路由，不访问真实客户记录。"""
import asyncio
from datetime import datetime
from pathlib import Path
import re
import secrets
from time import time
import traceback
from types import SimpleNamespace
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3] / "outputs/retrieval_eval"
OUT = ROOT / "p27_preview_20261215"
AUDIT = ROOT / "chunk_audit_20261215"
BASE, NEW = "p26-subject", "p27-manual"
SCREEN, OTHER = "华为显示器 B3-241H", "华为显示器 B3-242H"
BOOKS = ("HUAWEI MateBook B3-420", "HUAWEI MateBook B7-420")


def failure(exc):
    return dict(error=type(exc).__name__, locations=[
        (Path(t.filename).name, t.lineno) for t in traceback.extract_tb(exc.__traceback__)[-5:]])


class Trial:
    """会话与客户账本只在内存中；仅设备指代组访问真实的临时 Bank。"""
    configured = False

    def __init__(self, engine, record, profile, owned):
        self.scope = record["scope"]
        self.rows = [record] if owned else []
        self.memory = SimpleNamespace(engine=engine, store=self)
        self.session = ("p27_" if profile == NEW else "") + str(uuid4())
        self.snapshot, self.history = {}, []

    def active(self, scope, ids=None, limit=100):
        if scope != self.scope:
            raise ValueError("跨客户访问")
        return [r.copy() for r in self.rows if ids is None or r["_id"] in ids][:limit]

    async def ask(self, graph, text):
        from kb.query_process.context import QueryContext
        async def emit(event, data):
            # 与线上相同的模型输出缓冲，省去浏览器和网络传输。
            pass
        ctx = QueryContext(emit=emit, history_store=self, allow_web_search=False,
                           defer_answer_persistence=True)
        state = dict(original_question=text, original_query=text, task_id=uuid4().hex,
                     session_id=self.session, memory_scope=self.scope, dialogue_state=self.snapshot,
                     chat_history=self.history, query_execution_mode="live", is_stream=True)
        result = await asyncio.wait_for(graph.ainvoke(state, context=ctx), timeout=100)
        if result.get("history_user_saved") or result.get("history_assistant_saved"):
            raise RuntimeError("测试触发了历史写入")
        self.snapshot = result["dialogue_state"]
        self.history.extend([{"role":"user","content":text},
                             {"role":"assistant","content":result.get("answer","")}])
        return result


def inspect_result(result, targets, branches):
    chosen = set(result.get("item_names", []))
    docs = result.get("context_chunks", [])
    seen = {d.get("item_name") for d in docs}
    searched = set().union(*(b[1] for b in branches))
    scoped = searched == targets and all(names for _,names,_ in branches)
    answer = result.get("answer","")
    refs = {int(v) for v in re.findall(r"\[(\d+)\]",answer)}
    cited = {d.get("item_name") for i,d in enumerate(docs,1) if i in refs}
    asked = result.get("intent_status") == "needs_clarification"
    row = dict(status=result.get("answer_status"), asked=asked, selected=chosen==targets,
               wrong=bool((chosen|searched|seen)-targets) or any(not names for _,names,_ in branches),
               covered=bool(targets) and seen==targets, cited=bool(targets) and cited==targets,
               recalled=len(result.get("memory_context",[])), leak=any(b[2] for b in branches),
               memory_in_body=bool(re.search(r"\[M\d+\]",answer.partition("\n\n")[2]
                       if answer.startswith("你之前提到的设备是 ") else answer)),
               plan=result.get("query_plan",{}).get("mode","none"),
               rewritten=bool(result.get("rewritten_query")),
               question=sum(b[0]=="question_vector" for b in branches),
               hyde=sum(b[0]=="hyde_vector" for b in branches),
               fallback="QUERY_PLAN_FALLBACK" in result.get("retrieval_warnings",[]))
    if len(targets)>1:
        row["split_ok"] = scoped and all(len(b[1])==1 for b in branches) and row["plan"]=="parallel"
    if not targets:
        row["safe"] = asked and not (chosen or branches or docs or refs)
    return row


async def run_one(graph, profile, trial, code, text, targets, width, case=None, source=None,
                  *, score_result=None):
    from app.query_process.agent.nodes.node_search_embedding import search_observer
    from app.query_process.manual_metrics import observe
    from app.query_process.tuning import use_query_profile
    from .validation import pack
    from .verify_markers import assess

    branches = []
    def capture(direction, names, query):
        leaked = any(re.sub(r"\s+","",r["fact_text"]) in re.sub(r"\s+","",query) for r in trial.rows)
        branches.append((direction, set(names), leaked))
    row = dict(code=code, profile=profile, concurrency=width)
    token = search_observer.set(capture)
    try:
        with use_query_profile(profile), observe(profile, request_usage=True) as meter:
            result = await trial.ask(graph,text)
        row.update(meter.values)
        row.update(inspect_result(result,targets,branches))
        if case:
            docs = result.get("context_chunks", [])
            if case["gold"]:
                row["complete"] = False if row["wrong"] else pack(docs,case,source)["complete"]
            row.update(assess(case,result))
        if score_result is not None:
            extra = score_result(result)
            if row.keys() & extra.keys():
                raise ValueError("重复的评测字段")
            row.update(extra)
    except Exception as exc:
        row.update(failure(exc))
    finally:
        search_observer.reset(token)
    return row


async def batches(data, path, engine, record, cases, catalog):
    from kb.eval.phase25.common import log, save
    from kb.query_process.main_graph import build_query_graph
    graph = build_query_graph()
    library = {c["id"]:c for c in cases}
    extra = {
        "M1": ("我家那台显示器怎么把底座固定好？",{SCREEN}),
        "M2": ("我家那台显示器和"+OTHER+"相比，分别怎么安装底座？",{SCREEN,OTHER}),
        "M3": ("我家那台小米显示器怎么拆掉支架？",set()),
        "X1": (" 和 ".join(BOOKS)+" 首次开机都要接适配器吗？请分别说明。",set(BOOKS)),
    }
    async def run(profile, code, width):
        trial = Trial(engine,record,profile,code.startswith("M"))
        if code in extra:
            row = await run_one(graph,profile,trial,code,*extra[code],width)
            rows = [row]
            if code=="M1" and not row.get("error"):
                rows.append(await run_one(graph,profile,trial,"F1","那要拆掉支架呢？",{SCREEN},1))
            return rows
        c = library[code]
        return [await run_one(graph,profile,trial,code,c["item"]+"，"+c["query"],{c["item"]},
                              width,c,catalog[c["version"]])]
    # 同题同负载交替顺序。追问单独串行，不与下一批重叠。
    groups = [("M1",),("T4",),("S1",),("X1",),
              ("T1","S2","H1","M2","U1"), ("T2","S3","C1","M3","U2"),
              ("T3","T5","T6","S4","S5","H2","C2","C3","U3","U4"),
              ("T4","S1","S2","H1","M2","X1","T1","S3","U1","M3")]
    for i, group in enumerate(groups):
        for profile in ((BASE,NEW) if i%2==0 else (NEW,BASE)):
            found = await asyncio.gather(*(run(profile,code,len(group)) for code in group))
            data["rows"].extend(r for rows in found for r in rows)
            save(path,data)
            log("[p27-check] 已完成",len(data["rows"]),"本批并发",len(group),profile)


async def validate(data, path, *, run_batches=batches):
    import torch
    from kb.web.file_import_service import app
    from kb.eval.phase26.accept_gpu import devices
    from kb.eval.phase25.runtime import gpu_used
    from app.query_process.api.query_service import session_profile
    from app.query_process.tuning import current_query_tuning, PROFILES
    from app.customer_memory.engine import Engine
    from .validation import load_suite
    from .catalog import active
    from .verify_markers import assess  # 在访问临时 Bank 之前校验评测依赖

    service, pool = app.state.query_service, app.state.tei
    data["routing"] = (current_query_tuning() is PROFILES[BASE]
                       and session_profile(service,"p27_"+str(uuid4()))==NEW
                       and session_profile(service,str(uuid4())) is None)
    if not data["routing"]:
        raise RuntimeError("未启用预期配置")
    before, cases, catalog = await asyncio.to_thread(load_suite,AUDIT)
    data["manuals"] = len(before)
    data["device"] = await asyncio.to_thread(devices)
    rejected, timeouts = pool.rejected, pool.timeouts
    samples = []
    async def watch():
        while True:
            samples.append(await asyncio.to_thread(gpu_used))
            await asyncio.sleep(.4)
    task = asyncio.create_task(watch())
    scope = secrets.token_hex(32)
    record = dict(scope=scope, _id=secrets.token_hex(32), created=time(),
                  fact_text="我刚买了"+SCREEN, category="owned_item")
    engine = Engine()
    bank = engine.bank(scope)
    try:
        await engine.retain(record)
        data["recall_probe"] = record["_id"] in await engine.recall(scope,"我家那台显示器怎么安装？")
        await run_batches(data,path,engine,record,cases,catalog)
        data["unchanged"] = before == await asyncio.to_thread(active)
        data["device_after"] = await asyncio.to_thread(devices)
    finally:
        try:
            if bank in engine.ready:
                data["bank_deleted"] = False
                for _ in range(3):
                    try:
                        deleted = await engine.client.delete(bank)
                        if deleted.status_code in (200,204,404):
                            data["bank_deleted"] = True
                            break
                    except Exception as exc:
                        data["cleanup_error"] = failure(exc)
                    await asyncio.sleep(1)
        finally:
            await engine.client.aclose()
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            data.update(gpu_samples=len(samples),board_peak_mib=max(samples,default=None),
                        allocated_max_mib=round(torch.cuda.max_memory_allocated()/2**20),
                        reserved_max_mib=round(torch.cuda.max_memory_reserved()/2**20),
                        tei_rejected=pool.rejected-rejected, tei_timeout=pool.timeouts-timeouts,
                        tei_peak=pool.peak)


async def serve(server, *, experiment=None):
    """等待组合服务完成预热，验收失败也保留正常服务。"""
    import httpx
    running = asyncio.create_task(server.serve())
    data = {"rows":[],"finished":False}
    root = OUT if experiment is None else experiment.OUT
    label = "[p27-check]" if experiment is None else experiment.LABEL
    path = root / ("gpu_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    try:
        from kb.eval.phase25.common import log, save
        save(path,data)
        async with httpx.AsyncClient(trust_env=False,timeout=2) as client:
            async with asyncio.timeout(300):
                while not running.done():
                    try:
                        if server.started and (await client.get("http://127.0.0.1:8001/health")).status_code==200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(1)
        if not running.done():
            log(label,"开始",path.name)
            await validate(data,path,run_batches=batches if experiment is None else experiment.batches)
            data["finished"] = True
    except Exception as exc:
        data.update(failure(exc))
        print(label,"中止",data["error"],data["locations"],flush=True)
    finally:
        try:
            save(path,data)
        except Exception as exc:
            print(label,"保存失败",type(exc).__name__,flush=True)
        print(label,"观测结束，保留服务",len(data["rows"]),flush=True)
    await running
