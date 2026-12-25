"""仅供原批次第十题计时中断的审计续测。未运行部分和重测部分分开汇总。"""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
from time import perf_counter_ns

from .catalog import active, execute, info
from .phase30_holdout import digest
from .phase30_independent import exclusive, model_config
from .phase33_compare import OUT, ARMS, count_web, current, measure, revision, stats, summarize
from .phase33_blind import SEAL, load_suite

HERE = Path(__file__)
DEST = OUT.parent/"p33_acceptance"
START = "5dd0cb89cf4dd5a610ac5d9ada93f4d43bb1a11141cb9f8c6cdedab6fa189c3a"
PROFILES = ("p26-subject",*ARMS)


class TimedGraph:
    """只在客户端观察首个可见输出，不改传入状态、事件内容或实际检索。"""
    def __init__(self,graph):
        self.graph=graph
        self.zero_clock=0
        self.missing_clock=0

    async def ainvoke(self,state,*,context):
        t0=perf_counter_ns()
        first=None
        meter=current.get()
        async def forward(event,data):
            nonlocal first
            if first is None and event=="delta" and data["text"].strip():
                first=perf_counter_ns()
            await context.emit(event,data)
        out=await self.graph.ainvoke(state,context=replace(context,emit=forward))
        if meter is not None:
            if first is None:
                raise RuntimeError("未收到可见文本")
            t1=perf_counter_ns()
            self.zero_clock+=int(meter.values.get("first_visible_ms")==0)
            self.missing_clock+=int("first_visible_ms" not in meter.values)
            meter.values.update(first_visible_ms=max(first-t0,1)/1e6,total_ms=max(t1-t0,1)/1e6)
        return out


def verify():
    if (OUT/"blind.json").exists() or any(digest(OUT/f)!=START for f in ("blind_started.json","blind_ready.json")):
        raise RuntimeError("原始登记不匹配")
    recorded=json.loads((OUT/"blind_started.json").read_text("utf8"))
    target=dict(app=revision(),suite="blind",backend="milvus",config={**model_config(),"width":1,"web_allowed":False},
                profiles=list(PROFILES),seal=SEAL,loader=digest(HERE.with_name("phase33_blind.py")),
                count=28,setup_turns=4)
    if recorded!=target:
        raise RuntimeError("原始协议变化")
    return dict(**target,original_start=START,initial_complete=9,interrupted_at=10,
                reason="phase33_compare.py:153 first_visible_ms false",timer="client delta perf_counter_ns",
                continuation=digest(HERE))


def groups(rows):
    if not rows[PROFILES[0]]:
        return {}
    summary=summarize(rows)
    for p in PROFILES:
        for key,field in (("first","first_visible_ms"),("total","total_ms")):
            samples=[r[field] for r in rows[p] if not r["error"]]
            summary[p][key]=stats(samples) if samples else {"n":0}
    paired=summarize({p:rows[p] for p in ARMS})[ARMS[1]]
    return dict(vs_p26=summary,p33_vs_p32={k:paired[k] for k in
                ("common_pass","paired_saving_ms","gains","losses")})


def failure():
    return dict(passed=False,positive=False,wrong_scope=False,split=False,invalid_marker=False,
                web_used=False,asked=False,complete=False,cited=False,key_phrases=False,
                forbidden=False,source_valid=False,first_visible_ms=0,total_ms=0,subject_exact=0,
                subject_followup=0,web_suppressed=0,web_calls=0,web_errors=0,web_ms=0,hyde_deferred=0,
                hyde_saved=0,hyde_resumed=0,hyde=0,web_planned=False,web_candidates=0,plan_fallback=False,error=1)


async def run():
    from kb.query_process.main_graph import build_query_graph
    from kb.milvus_client import milvus_client
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings,encode_bge_texts
    from app.query_process.agent.nodes.node_rerank import score_documents
    import torch
    DEST.mkdir(exist_ok=True,parents=True)
    lock=DEST/"continuation_started.json"
    dest=DEST/"continuation.json"
    if lock.exists() or dest.exists():
        raise RuntimeError("已有审计续测")
    meta=verify()
    versions,cases,catalog=load_suite()
    if len(cases)!=28 or torch.cuda.mem_get_info()[0]<3000*2**20:
        raise RuntimeError("资源或题数异常")
    cfg=load_search_settings()
    if not milvus_client.get_client(cfg).has_collection(cfg.milvus_chunk_collection,timeout=10):
        raise RuntimeError("正式集合不可用")
    graph=TimedGraph(build_query_graph())
    encode_bge_texts(["显示器安装"],cfg)
    score_documents("显示器安装",[dict(text="安装底座",title="使用说明",source="local",source_type="milvus")])
    exclusive(lock,meta)
    all_rows={p:[] for p in PROFILES}
    result=dict(meta=meta)
    try:
        with count_web():
            for group,positions in (("untouched",range(10,28)),("technical_repeat",range(10))):
                rows={p:[] for p in PROFILES}
                for number,i in enumerate(positions,1):
                    k=i%3
                    for profile in PROFILES[k:]+PROFILES[:k]:
                        try:
                            row=await measure(graph,profile,cases[i],catalog,False)
                            row["error"]=0
                        except Exception as exc:
                            import traceback
                            frame=traceback.extract_tb(exc.__traceback__)[-1]
                            info(f"measurement exception={type(exc).__name__} location={Path(frame.filename).name}:{frame.lineno}")
                            row=failure()
                            row["positive"]=bool(cases[i]["gold"])
                        rows[profile].append(row)
                        all_rows[profile].append(row)
                    result[group]=groups(rows)
                    tmp=DEST/"progress.tmp"
                    tmp.write_text(json.dumps(result,ensure_ascii=False),encoding="utf8")
                    tmp.replace(DEST/"progress.json")
                    info(f"continuation {group} complete={number}/{len(positions)}")
                if verify()!=meta or active()!=versions:
                    raise RuntimeError("代码或版本变化")
        result.update(all_technical=groups(all_rows),zero_clock=graph.zero_clock,
                      missing_clock=graph.missing_clock)
        exclusive(dest,result)
        info("continuation saved aggregate")
    finally:
        milvus_client.close()


def main():
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2", ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0", TQDM_DISABLE="1")
    asyncio.run(run())


if __name__=="__main__":
    execute(main)
