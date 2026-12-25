"""单用户交替 A/B，开发集支持备份精确搜索，冻结盲测只走正式检索并只报汇总。"""
import argparse
import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime
import json
import math
import os
import re
import secrets
from time import monotonic
import unicodedata
from unittest.mock import patch
from statistics import median
from uuid import uuid4

from .catalog import ROOT, active, backup, execute, fingerprint, info
from .gpu_preview import Trial
from .phase28_blind import assess
from .phase30_independent import exclusive, model_config
from .phase32_integration import stamp
from app.query_process.citation_check import indices
from app.query_process.manual_metrics import current, observe
from app.query_process.tuning import use_query_profile
from app.query_process.agent.nodes.node_search_embedding import search_observer
from kb.query_process.context import QueryContext

OUT = ROOT / "outputs/retrieval_eval/p33_perf"
ARMS = ("p32-combined", "p33-combined")


@contextmanager
def count_web():
    """记录实际发起的网络检索，不把计划方向当成一次真实请求。"""
    import importlib
    module = importlib.import_module("app.query_process.agent.nodes.node_web_search_mcp")
    call = module.search_web_mcp

    async def measured(*args, **kwargs):
        meter = current.get()
        start = monotonic()
        try:
            return await call(*args, **kwargs)
        except Exception:
            if meter:
                meter.values["web_errors"] = meter.values.get("web_errors",0)+1
            raise
        finally:
            if meter:
                meter.values["web_calls"] = meter.values.get("web_calls",0)+1
                meter.values["web_ms"] = round(meter.values.get("web_ms",0)+1000*(monotonic()-start),1)
    with patch.object(module,"search_web_mcp",measured):
        yield

SHORT = (
    ("如何恢复出厂设置？",27,["恢复出厂设置","向上"],["恢复出厂设置","向上"]),
    ("亮度怎么设置？",18,["亮度","向上"],["亮度","向上"]),
    ("对比度怎么设置？",20,["对比度","0-100"],["对比度","0.{1,4}100"]),
    ("响应时间怎么设置？",21,["响应时间","极快"],["标准","极快"]),
    ("额定功率是多少？",None,[],[]),
    # 手册通过“使用本设备”的环境条件表达工作温度，不能按字面未出现判缺项。
    ("工作温度是多少？",34,["0℃～35℃","使用本设备"],[r"(?<!\d)0(?:°c?|摄氏度|度)?(?:~|至|到|–|—|-|与|和)35(?:°c|摄氏度|度)"]),
)


def short_cases():
    from .gpu_preview import SCREEN
    versions = active()
    v, name, path = next(t for t in versions if t[1] == SCREEN)
    rows = backup(path)
    cases = []
    for i,(q,index,terms,checks) in enumerate(SHORT):
        gold = []
        if index is not None:
            hit, = [r for r in rows if r["index"] == index]
            if not all(t in hit["content"] for t in terms):
                raise ValueError("旧场景锚点漂移")
            gold = [dict(version=v, pk=hit["pk"], terms=terms)]
        elif any(re.search(r"功率|功耗|\d\s*(?:[wW]\b|瓦)",r["content"]) for r in rows):
            raise ValueError("缺项已出现")
        cases.append(dict(id=f"T{i+1}",items=[name],query=name+" "+q,checks=checks,gold=gold,
                          forbidden=r"\d+(?:\.\d+)?(?:瓦|w|°c|摄氏度|度)"))
    return versions,cases,{v:{r["pk"]:r for r in rows}}


def grade(case, result, catalog, calls):
    """网页保留编号位置。任何网页角标、越界、错型号、缺失原始文档均不能通过。"""
    docs = result.get("context_chunks") or []
    answer = unicodedata.normalize("NFKC",result.get("answer") or "")
    refs = indices(answer)
    local = {i for i,d in enumerate(docs,1) if d.get("source_type") == "milvus"}
    invalid = (any(i<1 or i>len(docs) for i in refs)
               or bool(re.search(r"\[(?:\d{7,}|[mM]\d+)\]",answer)))
    web_used = any(i not in local for i in refs if 1<=i<=len(docs))
    # 仅将本地切片和相应角标投影到旧题评分器，避免网页误算错型号或挪动引文。
    remap = {i:j for j,i in enumerate(sorted(local),1)}
    projected = re.sub(r"\[(\d{1,6})\]",lambda m:f"[{remap[int(m[1])]}]" if int(m[1]) in local else "",answer)
    marks = assess(case, {**result,"answer":projected,
                          "context_chunks":[docs[i-1] for i in sorted(local)]},catalog)
    expected = set(case["items"])
    targets = [set(names) for _,names in calls]
    scope = bool(targets) and all(t and t<=expected for t in targets) and set.union(*targets)==expected
    split = (len(expected)==1 or ((result.get("query_plan") or {}).get("mode")=="parallel"
                                 and all(len(t)==1 for t in targets)))
    ok = bool(marks.get("strict",marks.get("gap_without_value")))
    return dict(passed=ok and scope and split and not invalid and not web_used,
                positive=bool(case["gold"]), wrong_scope=marks["wrong"] or not scope,
                split=split, invalid_marker=invalid, web_used=web_used, asked=marks["asked"],
                complete=marks.get("complete",False), cited=marks.get("all_sources_cited",False),
                key_phrases=marks.get("key_phrases",False),
                forbidden=marks.get("forbidden_value",False), source_valid=marks["source_valid"])


class Customer(Trial):
    async def request(self, graph, question, web):
        deltas = []
        async def emit(event, data):
            if event=="delta":
                deltas.append(data["text"])
        ctx = QueryContext(emit=emit, history_store=self, allow_web_search=web,
                           defer_answer_persistence=True)
        state = dict(original_question=question, original_query=question, task_id=uuid4().hex,
                     session_id=self.session, memory_scope=self.scope, dialogue_state=self.snapshot,
                     chat_history=list(self.history), query_execution_mode="live", is_stream=True)
        result = await asyncio.wait_for(graph.ainvoke(state,context=ctx),timeout=120)
        if (result.get("history_user_saved") or result.get("history_assistant_saved")
                or not deltas or "".join(deltas)!=result["answer"]):
            raise RuntimeError("会话隔离或流式输出异常")
        self.snapshot = result["dialogue_state"]
        self.history.extend([dict(role="user",content=question),
                             dict(role="assistant",content=result["answer"],item_names=result["item_names"])])
        return result


async def measure(graph, profile, case, catalog, web):
    customer = Customer(None,{"scope":secrets.token_hex(32)},profile,False)
    calls = []
    with use_query_profile(profile):
        for question in case.get("setup",[]):
            await customer.request(graph,question,web)
        token = search_observer.set(lambda d,n,_:calls.append((d,n)))
        try:
            with observe(profile) as meter:
                result = await customer.request(graph,case["query"],web)
        finally:
            search_observer.reset(token)
    row = grade(case,result,catalog,calls)
    for k in ("first_visible_ms","total_ms","subject_exact","subject_followup","web_suppressed",
              "web_calls","web_errors","web_ms",
              "hyde_deferred","hyde_saved","hyde_resumed"):
        row[k] = meter.values.get(k,0)
    if not row["first_visible_ms"]:
        raise RuntimeError("未采到首段")
    row["hyde"] = sum(d=="hyde_vector" for d,_ in calls)
    row["web_planned"] = "web_search" in result.get("retrieval_plan",{}).get("enabled_directions",[])
    row["web_candidates"] = sum(d["source_type"]=="web" for d in result.get("context_chunks",[]))
    row["plan_fallback"] = "QUERY_PLAN_FALLBACK" in result.get("retrieval_warnings",[])
    return row


def stats(samples):
    values = sorted(samples)
    return dict(n=len(values),p50_ms=round(median(values),1),p95_ms=round(values[math.ceil(.95*len(values))-1],1))


def summarize(arms):
    summary = {}
    for profile,rows in arms.items():
        summary[profile] = {k:sum(r[k] for r in rows) for k in rows[0] if not k.endswith("_ms")}
        summary[profile].update(n=len(rows),
            positive_pass=sum(r["positive"] and r["passed"] for r in rows),
            negative_pass=sum(not r["positive"] and r["passed"] for r in rows),
            first=stats(r["first_visible_ms"] for r in rows),
            total=stats(r["total_ms"] for r in rows))
    baseline = next(iter(arms.values()))
    for p,rows in list(arms.items())[1:]:
        pairs = list(zip(baseline,rows,strict=True))
        same = [(a,b) for a,b in pairs if a["passed"] and b["passed"]]
        summary[p].update(gains=sum(not a["passed"] and b["passed"] for a,b in pairs),
                          losses=sum(a["passed"] and not b["passed"] for a,b in pairs),
                          common_pass=len(same),
                          paired_saving_ms=round(median(a["first_visible_ms"]-b["first_visible_ms"]
                                    for a,b in same),1) if same else None)
    return summary


def revision():
    from .phase30_holdout import digest
    here = ROOT/"kb/eval/manual_audit"
    return fingerprint([stamp(),*[digest(here/f) for f in (
        "phase33_backup.py","phase33_compare.py","phase28_blind.py","gpu_preview.py")]])


def registration(meta,prepare):
    """离线登记不执行主图。正式首跑必须同批代码、题集、评测器和策略。"""
    path = OUT/"blind_ready.json"
    if any((OUT/file).exists() for file in ("blind_started.json","blind.json")):
        raise RuntimeError("独立盲测已启动，拒绝重复")
    if prepare and not path.exists():
        exclusive(path,meta)
    if not path.is_file() or json.loads(path.read_text("utf8"))!=json.loads(json.dumps(meta)):
        raise RuntimeError("缺少盲测预登记或配置已变更")


async def run(suite, backend, web, ablate=False):
    from kb.query_process.main_graph import build_query_graph
    from kb.milvus_client import milvus_client
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings,encode_bge_texts
    from app.query_process.agent.nodes.node_rerank import score_documents
    import torch
    blind = suite in ("blind","prepare")
    if blind:
        if backend!="milvus" or ablate or web:
            raise ValueError("封存集只允许正式库、固定配置、禁止网页外发")
        from .phase33_blind import load_suite, SEAL
    else:
        from .phase29_blind import load_suite, SEAL
    arms = (("p26-subject", *ARMS) if blind else
            (ARMS[0],"p33-subject","p33-local","p33-hyde",ARMS[1]) if ablate else ARMS)
    policy = model_config()
    policy.update(width=1,web_allowed=web)
    OUT.mkdir(parents=True,exist_ok=True)
    name = "blind" if blind else suite+"_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dest = OUT/(name+".json")
    if blind and (dest.exists() or (OUT/"blind_started.json").exists()):
        raise RuntimeError("独立盲测已启动，拒绝重复")
    info(f"preflight suite={suite} backend={backend}")
    versions,cases,catalog = short_cases() if suite=="short" else load_suite()
    code = revision()
    meta = dict(app=code,suite=suite,backend=backend,config=policy,profiles=arms,
                seal=fingerprint(cases) if suite=="short" else SEAL)
    if blind:
        from .phase30_holdout import digest
        meta.update(suite="blind",loader=digest(ROOT/"kb/eval/manual_audit/phase33_blind.py"),
                    count=len(cases),setup_turns=sum(len(c.get("setup",[])) for c in cases))
        registration(meta,suite=="prepare")
        if suite=="prepare":
            info(f"registered count={len(cases)} no_inference=True")
            return
    if torch.cuda.mem_get_info()[0] < 3000*2**20:
        raise RuntimeError("显存不足")
    source = nullcontext()
    if backend=="backup":
        from .phase33_backup import BackupIndex
        source = BackupIndex(versions).bind()
    else:
        cfg = load_search_settings()
        if not milvus_client.get_client(cfg).has_collection(cfg.milvus_chunk_collection,timeout=10):
            raise RuntimeError("缺少手册集合")
    graph = build_query_graph()
    info("warmup GPU")
    encode_bge_texts(["显示器安装"],load_search_settings())
    score_documents("显示器安装",[dict(text="安装底座",title="使用说明",source="local",source_type="milvus")])
    if blind:
        exclusive(OUT/"blind_started.json",meta)
    rows = {p:[] for p in arms}
    try:
        with source, count_web():
            for i,case in enumerate(cases):
                order = arms[i%len(arms):] + arms[:i%len(arms)]
                for profile in order:
                    row = await measure(graph,profile,case,catalog,web)
                    rows[profile].append(row)
                    if not blind:
                        info(f"dev step={i+1}/{len(cases)} arm={profile} pass={row['passed']} first_ms={row['first_visible_ms']:.0f}")
                if blind:
                    info(f"blind complete={i+1}/{len(cases)}")
        if code!=revision() or versions!=active() or policy!={**model_config(),"width":1,"web_allowed":web}:
            raise RuntimeError("代码、目录或配置漂移")
        report = dict(**meta,summary=summarize(rows))
        if not blind:
            report["rows"] = rows
        exclusive(dest,report)
        info(f"saved {dest.name}")
    finally:
        milvus_client.close()


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("suite",choices=("dev","short","prepare","blind"))
    cli.add_argument("--backend",choices=("backup","milvus"),default="backup")
    cli.add_argument("--allow-web",action="store_true")
    cli.add_argument("--ablate",action="store_true")
    args = cli.parse_args()
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2", ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0", TQDM_DISABLE="1")
    asyncio.run(run(args.suite,args.backend,args.allow_web,args.ablate))


if __name__ == "__main__":
    execute(main)
