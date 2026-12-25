"""独立进程运行冻结的三组主图，仅保存盲测汇总。"""
import argparse
import asyncio
from contextvars import ContextVar
from dataclasses import asdict, replace
from datetime import datetime
import os
import secrets
from threading import Lock
from unittest.mock import patch

from app.query_process.tuning import PROFILES, use_query_profile
from kb.eval.phase25.common import get,save
from .catalog import active,execute,info,fingerprint
from .phase28_run import blind_grade,totals
from .phase28_blind import normalize
from .gpu_preview import Trial,run_one
from .phase29_gate import OUT,BASE,RAW,PATH,ARMS,decision,fixed,stamp

_trace=ContextVar("diagnostics",default=None)


def observe_scoring(function):
    # 只在内存记录模型实际收到的问题和打分对象，评分过程中不可见标注。
    def observe(query,docs,config=None):
        result=function(query,docs,config)
        current=_trace.get()
        if current is not None:
            lock,seen=current
            with lock:
                for d in docs:
                    if d.get("source_type")=="milvus" and d.get("pk") is not None:
                        seen.setdefault(d["pk"],[]).append((query,docs))
        return result
    return observe


def structural(case,result,catalog,seen):
    """只在本次答案生成之后，按标注原文核验未保留原因。只返回布尔值。"""
    from app.query_process.manual_tables import TABLE,extra_pairs
    from app.query_process.manual_ranking import section_texts
    from app.query_process.tuning import current_query_tuning
    from app.query_process.manual_context import _join,project_metadata
    from app.lm.reranker_utils import load_reranker_config
    from tokenizers import Tokenizer
    from .catalog import ROOT,source_key
    docs=result.get("context_chunks",[])
    supplied={d["pk"]:d for d in docs if d.get("pk") is not None}
    flags=dict(context_cut=False,table_cut=False,multi_hop=False,large_body=False)
    def fit(terms,text):
        return all(normalize(t) in normalize(text) for t in terms)
    for g in case["gold"]:
        pk,terms=g["pk"],g["terms"]
        source=catalog[g["version"]]
        origin=source[pk]
        text=origin["content"]
        if pk in supplied:
            d=supplied[pk]
            if not fit(terms,d["text"]) and d.get("context_truncated") and fit(terms,text):
                flags["context_cut"]=True
            continue
        flags["large_body"] |= len(text)>1200
        # 1024 token 以上本身不算失分。核验锚点确实位于不可见部分，另有可见窗口则排除。
        if TABLE.search(text) and seen.get(pk):
            config=load_reranker_config()
            tokenizer=Tokenizer.from_file(str(ROOT/config.model_path/"tokenizer.json"))
            tokenizer.enable_truncation(max_length=config.max_length)
            all_cut=True
            for q,rows in seen[pk]:
                i=next(i for i,d in enumerate(rows) if d.get("pk")==pk)
                candidates=[(d.get("title","").strip()+"\n"+d["text"]).strip() for d in rows]
                tuning=current_query_tuning()
                if tuning.heading_view!="raw":
                    candidates=section_texts(q.strip(),rows,candidates,config,tuning.heading_view)
                view=candidates[i]
                encoding=tokenizer.encode(q,view)
                end=max((o[1] for o,s in zip(encoding.offsets,encoding.sequence_ids) if s==1),default=0)
                windows=[v for j,v in extra_pairs(q,rows,config) if j==i] if tuning.table_views else []
                if not encoding.overflowing or fit(terms,view[:end]+"\n"+"\n".join(windows)):
                    all_cut=False
            flags["table_cut"] |= all_cut
        if case["kind"]!="steps":
            continue
        scope=[v for v in source.values() if source_key(v)==source_key(origin)
               and v.get("section_index")==origin.get("section_index")]
        by_index={r["index"]:dict(metadata=project_metadata(r),text=r["content"]) for r in scope}
        seeds=[r["index"] for r in scope if r["pk"] in supplied and not supplied[r["pk"]].get("neighbor_of")]
        if not seeds or min(abs(i-origin["index"]) for i in seeds)<2:
            continue
        for i in seeds:
            lo,hi=sorted((i,origin["index"]))
            if all(j in by_index and j+1 in by_index and _join(by_index[j],by_index[j+1]) for j in range(lo,hi)):
                flags["multi_hop"]=True
    return flags


def summarize(rows,n):
    common=None
    arms={}
    for p in ARMS:
        items=[r for r in rows if r["profile"]==p]
        if len(items)!=n or {r["code"] for r in items}!=set(range(n)):
            raise ValueError("incomplete blind group")
        arms[p]=items
        ok={r["code"] for r in items if "first_body_ms" in r and "error" not in r}
        common=ok if common is None else common&ok
    summary={}
    for p,items in arms.items():
        s=totals(items,common)
        failures=[r for r in items if r["positive"] and not r.get("strict")]
        s.update(confirmed_structure=sum(any(r.get(k) for k in ("table_cut","multi_hop","context_cut"))
                                         for r in failures),
                 structural_signals={k:sum(bool(r.get(k)) for r in failures)
                     for k in ("table_cut","multi_hop","context_cut","large_body")},
                 missing_evidence=sum(not r.get("complete") for r in failures),
                 cited_or_terms=sum(bool(r.get("complete")) for r in failures),
                 failure_clarifications=sum(bool(r.get("asked")) for r in failures))
        summary[p]=s
    return summary


async def evaluate(graph,profiles,cases,catalog,assess):
    from app.query_process.agent.nodes import node_rerank as rank
    rows=[]
    async def ask(i,p):
        case=cases[i]
        trial=Trial(None,dict(scope=secrets.token_hex(32)),p,False)
        trace={}
        def score(result):
            data=blind_grade(assess,case,result,catalog)
            if case["gold"] and not data["complete"] and not data["wrong_scope"] and data["source_valid"]:
                # run_one 的答题上下文已退出，复核同版窗口需要显式恢复本题策略。
                with use_query_profile(p):
                    data.update(structural(case,result,catalog,trace))
            return data
        token=_trace.set((Lock(),trace))
        try:
            r=await run_one(graph,p,trial,i,case["query"],set(case["items"]),5,score_result=score)
        finally:
            _trace.reset(token)
        r["positive"]=bool(case["gold"])
        return r
    with patch.object(rank,"score_documents",observe_scoring(rank.score_documents)):
        for b,start in enumerate(range(0,len(cases),5)):
            idx=b%len(profiles)
            for p in profiles[idx:]+profiles[:idx]:
                batch=await asyncio.gather(*(ask(i,p) for i in range(start,start+5)))
                rows.extend(batch)
                failures=[r for r in batch if "error" in r]
                info(f"arm={p} done={len(rows)} errors={len(failures)}")
                for r in failures:
                    info(f"{r['error']} {r['locations']}")
    return summarize(rows,len(cases))


def configure(flags):
    shared=replace(PROFILES["p28-answer"],**flags)
    if set(flags)!={"gap_only","table_kv","adjacent_steps"}:
        raise ValueError("unknown experiment flags")
    return {RAW:shared, PATH:replace(shared,heading_view="path2")}


async def run(args):
    import torch
    from kb.milvus_client import milvus_client
    from kb.query_process.main_graph import build_query_graph
    from . import phase29_blind as blind
    from kb.import_process.bge_embeddings import encode_bge_texts
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.lm.reranker_utils import score_pairs,load_reranker_config
    flags=dict(gap_only=args.gap,table_kv=args.table,adjacent_steps=args.steps)
    frozen=stamp()
    diag=fixed()
    settings=load_search_settings()
    rank_config=load_reranker_config()
    if settings.bge_device!=args.device or rank_config.device!=args.device:
        raise ValueError("device settings")
    info("preflight model and anchors")
    if args.device=="cuda:0":
        if torch.cuda.mem_get_info()[0]<3000*2**20:
            raise RuntimeError("insufficient GPU headroom")
    else:
        torch.set_num_threads(5)
    encode_bge_texts(["设备预热"],settings)
    score_pairs("手册预热",["本机离线检查"],rank_config)
    before,cases,sources=blind.load_suite()
    if len(cases)!=20 or sum(bool(c["gold"]) for c in cases)!=16 or fingerprint(get(blind.SUITE))!=blind.SEAL:
        raise ValueError("invalid sealed set")
    model=configure(flags)
    graph=build_query_graph()
    with patch.dict(PROFILES,model):
        try:
            # 预热调用与新题无交集，不写历史或读取客户账本。
            from .gpu_preview import SCREEN
            probe=await run_one(graph,PATH,Trial(None,dict(scope=secrets.token_hex(32)),PATH,False),
                          -1,SCREEN+"底座如何固定？",{SCREEN},1)
            if "error" in probe:
                info(f"{probe['error']} {probe['locations']}")
                raise RuntimeError("preflight failed")
            if args.preflight:
                info("preflight complete, no blind inference")
                return
            report=dict(device=args.device,stamp=frozen,seal=blind.SEAL,flags=flags,diagnostics=diag,
                        profiles={p:asdict(PROFILES[p]) for p in ARMS},finished=False)
            if stamp()!=frozen or before!=active():
                raise RuntimeError("preflight drift")
            path=OUT/("blind_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
            save(path,report)
            info(f"frozen {path.name} launching 60")
            summary=await evaluate(graph,ARMS,cases,sources,blind.assess)
            if frozen!=stamp() or before!=active():
                raise RuntimeError("experiment drift")
            verdict=decision(diag,summary,flags)
            report.update(summary=summary,decision=verdict,finished=True)
            if args.device=="cuda:0":
                report["peak_allocated_mib"]=round(torch.cuda.max_memory_allocated()/2**20,2)
            save(path,report)
            info(f"verified summary={path.name} recommendation={verdict['recommendation']}")
        finally:
            milvus_client.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--device",choices=("cpu","cuda:0"),default="cuda:0")
    for name in ("gap","table","steps","preflight"):
        parser.add_argument("--"+name,action="store_true")
    args=parser.parse_args()
    fp16="true" if args.device=="cuda:0" else "false"
    os.environ.update(BGE_M3_DEVICE=args.device,RERANKER_DEVICE=args.device,BGE_M3_USE_FP16=fp16,
                      RERANKER_USE_FP16=fp16,RERANKER_BATCH_SIZE="2",ANSWER_LLM_TEMPERATURE="0")
    asyncio.run(run(args))


if __name__=="__main__":
    execute(main)
