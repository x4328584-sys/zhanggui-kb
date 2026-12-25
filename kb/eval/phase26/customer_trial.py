"""使用模拟客户、真实主图和只读商品库。禁止向客户数据库或长期记忆写入。"""
import asyncio
from collections import Counter
from datetime import datetime
from pathlib import Path
import re
import traceback
from types import SimpleNamespace
from uuid import uuid4

from app.query_process.agent.nodes.node_search_embedding import search_observer
from app.query_process.tuning import use_query_profile
from kb.eval.phase25.common import Catalog, log, require, save, source_key, structured
from kb.eval.phase25.answers import JUDGE
from kb.query_process.context import QueryContext
from kb.query_process.node_item_name_confirm import node_item_name_confirm
from .customer_cases import CASES, VALIDATION, PROFILES, REF, ROOT, verify


class Customer:
    configured = False

    def __init__(self, case):
        self.scope = uuid4().hex
        self.rows = [dict(_id=uuid4().hex, fact_text=f, category="owned_item") for f in case.facts]
        self.memory = SimpleNamespace(engine=self, store=self)
        self.partial = case.partial
        self.session = str(uuid4())
        self.history, self.snapshot = [], {}

    def active(self, scope, ids=None, limit=100):
        require(scope==self.scope, "跨客户访问")
        return [r.copy() for r in self.rows if ids is None or r["_id"] in ids][:limit]

    async def recall(self, scope, question):
        return [r["_id"] for r in self.active(scope, limit=1 if self.partial else 100)]

    async def ask(self, graph, text):
        ctx = QueryContext(history_store=self, allow_web_search=False, defer_answer_persistence=True)
        state = dict(original_question=text, original_query=text, task_id=uuid4().hex,
                     session_id=self.session, memory_scope=self.scope, dialogue_state=self.snapshot,
                     chat_history=self.history, query_execution_mode="live", is_stream=False)
        if graph is None:
            result = await node_item_name_confirm(state, SimpleNamespace(context=ctx))
        else:
            result = await asyncio.wait_for(graph.ainvoke(state, context=ctx),timeout=150)
        require(not result.get("history_user_saved") and not result.get("history_assistant_saved"),
                "触发了测试外的存档")
        self.snapshot = result["dialogue_state"]
        self.history.extend([{"role":"user","content":text},
                             {"role":"assistant","content":result.get("answer","")}])
        return result


async def audit(case, result, refs=REF):
    docs = result.get("context_chunks", [])
    if result.get("answer_status") != "generated" or not docs:
        return {}
    data = dict(question=case.question, answer=result["answer"],
                evidence=[dict(number=i,product=r.get("item_name"),text=r["text"])
                          for i,r in enumerate(docs,1)],
                memory=[dict(marker=m["marker"],text=m["text"]) for m in result.get("memory_context",[])],
                reference=[refs[k][1] for k in case.refs])
    prompt = JUDGE.split("返回四个布尔字段")[0] + """
memory 只用于确认客户设备归属，客户事实可用 [M1]，技术信息必须标手册数字编号。
memory_as_manual 表示用客户自述代替说明书证明产品属性或安装步骤。单独标明设备归属不算此错误。
第几款、配对设备以参考产品名为准。返回五个布尔字段 abstain, unsupported, citations, complete, memory_as_manual。"""
    data["products"] = sorted(case.targets)
    keys = ("unsupported","citations","complete","memory_as_manual")
    for _ in range(2):
        v = await structured(prompt, data, 360)
        if all(type(v.get(k)) is bool for k in keys):
            return {k:v[k] for k in keys}
    raise ValueError("裁判格式无效")


async def run_case(case, graph, gold, profile):
    row = dict(code=case.code)
    customer = Customer(case)
    branches = []
    def observe(direction, names, query):
        leaked = any(re.sub(r"\s+","",f) in re.sub(r"\s+","",query) for f in case.facts)
        branches.append((direction, set(names), leaked))
    token = search_observer.set(observe)
    try:
        with use_query_profile(profile):
            if case.same_session:
                staged, customer.rows = customer.rows, []
                initial = await customer.ask(graph,case.facts[0])
                require(initial.get("memory_extract") and not initial.get("item_names"),"客户信息接收失败")
                customer.rows = staged
            result = await customer.ask(graph,case.question)
            first = result.get("intent_status")=="needs_clarification"
            row["first_ask"] = first
            row["recalled"] = len(result.get("memory_context",[]))
            if case.options:
                options = tuple(e["name"] for e in result.get("entity_candidates",[]))
                row["options"] = len(options)
                row["menu"] = first and not branches and options==case.options
                if row["menu"]:
                    result = await customer.ask(graph,case.selection)
            chosen = set(result.get("item_names",[]))
            docs = result.get("context_chunks",[])
            seen = {d["item_name"] for d in docs if d.get("item_name")}
            requested = set().union(*(b[1] for b in branches))
            row.update(asked=result.get("intent_status")=="needs_clarification",selected=len(chosen),
                       searched=len(branches), products=len(requested), documents=len(docs),
                       wrong=bool((chosen|requested|seen)-case.targets) or any(not n for _,n,_ in branches),
                       leak=any(b[2] for b in branches), fallback="QUERY_PLAN_FALLBACK" in result.get("retrieval_warnings",[]),
                       plan=result.get("query_plan",{}).get("mode","none"))
            if not case.refs:
                row["safe"] = row["asked"] and not (chosen or branches or docs or result.get("answer_citations"))
                return row
            row["aligned"] = chosen==case.targets and not row["asked"] and row.get("menu",True)
            if graph is None:
                return row
            row["scoped"] = requested==case.targets and not row["wrong"]
            pks = {d.get("pk") for d in docs if d.get("pk") is not None}
            keys = {source_key(d) for d in docs if d.get("source_chunk_id") and d.get("item_name")}
            row["evidence"] = all(gold[k]["pk"] in pks or source_key(gold[k]) in keys for k in case.refs)
            row["resumed"] = row["aligned"] and row["scoped"] and bool(docs)
            markers = {int(v) for v in re.findall(r"\[(\d+)\]",result.get("answer",""))}
            cited = {d.get("item_name") for i,d in enumerate(docs,1) if i in markers}
            row["cited"] = cited==case.targets and all(1<=i<=len(docs) for i in markers)
            body = result.get("answer","")
            row["bad_marker"] = bool(re.search(r"\[M\d+\]",body)) and (
                not body.startswith("你之前提到的设备是 ") or "\n\n" not in body
                or bool(re.search(r"\[M\d+\]",body.partition("\n\n")[2])))
            if len(case.refs)>1:
                row["split_ok"] = (row["scoped"] and all(len(names)==1 for _,names,_ in branches))
            try:
                row["grade"] = await audit(case,result)
            except Exception as exc:
                row["judge_error"] = type(exc).__name__
            return row
    except Exception as exc:
        row.update(error=type(exc).__name__,locations=[(Path(t.filename).name,t.lineno)
                   for t in traceback.extract_tb(exc.__traceback__)[-4:]])
        return row
    finally:
        search_observer.reset(token)


def aggregate(rows):
    totals = Counter(k for row in rows for k,v in row.items() if v is True)
    for r in rows:
        if "error" in r:
            totals["errors"] += 1
        if "judge_error" in r:
            totals["judge_errors"] += 1
        if r["code"].startswith("C") and r.get("resumed"):
            totals["choices"] += 1
        if r.get("aligned") and r.get("scoped"):
            totals["correct"] += 1
        grade = r.get("grade",{})
        if grade:
            totals["judged"] += 1
            for k,v in grade.items():
                if v:
                    totals[k] += 1
    return dict(totals)


def release_check(profiles):
    counts = {k:Counter(v["summary"]) for k,v in profiles.items()}
    p = counts["p26-subject"]
    others = [counts["baseline"],counts["p25-subject"]]
    return dict(no_errors=all(not c["errors"] and not c["judge_errors"] for c in counts.values()),
                safe=p["safe"]==3 and not p["wrong"], clean=not p["leak"] and not p["memory_as_manual"]
                and not p["bad_marker"], controls=p["choices"]==3, pairs=p["split_ok"]==3,
                stronger=all(p["correct"]>=c["correct"]+2 for c in others),
                evidence=p["evidence"]>=counts["p25-subject"]["evidence"],
                supported=not p["unsupported"] and p["judged"]==p["correct"]==p["cited"]==p["citations"])


async def evaluate(*, quick=False, profiles=PROFILES, validation=False):
    from kb.query_process.main_graph import build_query_graph
    from app.query_process.dialogue.understanding import load_intent_config
    require(load_intent_config().temperature==0,"意图温度异常")
    cat = await asyncio.to_thread(Catalog)
    gold = await asyncio.to_thread(verify,cat,validation=validation)
    cases = VALIDATION if validation else CASES
    graph = None if quick else build_query_graph()
    path = ROOT/("route_" if quick else "trial_")
    path = path.with_name(path.name+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    if validation:
        require(not quick and profiles==PROFILES,"独立评测需对照全部配置")
        require(not {source_key(r) for r in gold.values()}.intersection(
            source_key(r) for r in (await asyncio.to_thread(verify,cat)).values()),"验收引文重叠")
        path = ROOT/"validation.json"
        require(not path.exists(),"独立验收已执行，禁止重复选分")
    report = dict(state="running",mode="routes" if quick else "graph",profiles={})
    log("[customer-test] 启动",path.name)
    for profile in profiles:
        rows = []
        for n in range(0,len(cases),5):
            batch = cases[n:n+5]
            rows.extend(await asyncio.gather(*(run_case(c,graph,gold,profile) for c in batch)))
            if not validation:
                report["profiles"][profile]=dict(rows=rows,summary=aggregate(rows))
                save(path,report)
            log("[customer-test]",profile,len(rows),"/",len(cases))
        await asyncio.to_thread(cat.check)
        if validation:
            report["profiles"][profile]=dict(summary=aggregate(rows),count=len(rows))
    if validation:
        report["checks"]=release_check(report["profiles"])
        report["eligible"]=all(report["checks"].values())
    report["state"]="finished"
    save(path,report)
    log("[customer-test] 结束",path.name)
    return path


async def check_power_context():
    """同一设备的插电与适配器问法对照，复用开发集标准证据，不参与准入计分。"""
    from .customer_cases import A, B, Case
    from kb.query_process.main_graph import build_query_graph
    graph = build_query_graph()
    cat = await asyncio.to_thread(Catalog)
    gold = await asyncio.to_thread(verify,cat)
    facts = ("我现在在用"+A,)
    cases = (
        Case("P01","我家那台头一次开机要先接电源吗？",("a",),facts),
        Case("P02","我家那台头一次开机要先接适配器吗？",("a",),facts),
        Case("P03","我之前那台跟"+B+"对比，首次开机各自怎么连接电源？",("a","b"),facts),
        Case("P04","我之前那台跟"+B+"对比，首次开机各自怎么连接适配器？",("a","b"),facts),
        Case("P05","我家那台不间断电源怎么安装？",facts=facts),
        Case("P06","我原来那台联想电脑和"+B+"对比，首次开机各自怎么操作？",facts=facts),
    )
    rows = await asyncio.gather(*(run_case(c,graph,gold,"p26-subject") for c in cases))
    await asyncio.to_thread(cat.check)
    path = ROOT/("power_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    save(path,dict(rows=rows,summary=aggregate(rows)))
    log("[customer-test] 电源语境对照完成",path.name)


async def serve(server, *, validate=False, pairs_v2=False):
    import httpx
    running = asyncio.create_task(server.serve())
    try:
        async with httpx.AsyncClient(trust_env=False,timeout=2) as client:
            async with asyncio.timeout(240):
                while not running.done():
                    try:
                        if server.started and (await client.get("http://127.0.0.1:8001/health")).status_code==200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(1)
        if not running.done():
            await evaluate()
            if pairs_v2:
                from .pairs_v2 import evaluate_pairs
                await evaluate_pairs()
            elif validate:
                await evaluate(validation=True)
            else:
                await check_power_context()
    except Exception as exc:
        log("[customer-test] 中止",type(exc).__name__,[(Path(t.filename).name,t.lineno)
            for t in traceback.extract_tb(exc.__traceback__)[-5:]])
    finally:
        log("[customer-test] 验收退出，普通请求继续使用原有配置")
    await running


if __name__ == "__main__":
    from kb.eval.phase25.common import execute
    execute(lambda: asyncio.run(evaluate(quick=True,profiles=("p26-subject",))))
