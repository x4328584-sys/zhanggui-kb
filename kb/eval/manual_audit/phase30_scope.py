"""P29 已揭晓组作为回归，按匿名序号跟踪主体、规划、范围和数字角标。"""
import argparse
import asyncio
from contextvars import ContextVar
from datetime import datetime
import os
import re
import secrets
from unittest.mock import patch

from .catalog import active,execute,info,ROOT
from .phase29_blind import load_suite,assess,SEAL
from .gpu_preview import Trial,run_one
from .phase28_run import blind_grade,totals
from kb.eval.phase25.common import save

OUT=ROOT/"outputs/retrieval_eval/p30_20261219"
trace=ContextVar("scope_trace",default=None)


def markers(text):
    return {int(m) for m in re.findall(r"\[(\d{1,9})\]",text)}


def check_refs(text,docs):
    unknown={k for k in markers(text) if not 1<=k<=len(docs)}
    in_source=set().union(*(markers(d["text"]) for d in docs))
    return dict(bad_count=len(unknown),also_in_source=len(in_source & unknown),
                source_marks=len(in_source))


async def replay(profile):
    import torch
    from kb.query_process.main_graph import build_query_graph
    from kb.milvus_client import milvus_client
    from app.query_process.dialogue import subjects
    from app.query_process.agent.nodes import node_answer_output as output
    from app.query_process.tuning import PROFILES
    from kb.import_process.bge_embeddings import encode_bge_texts
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.lm.reranker_utils import load_reranker_config,score_pairs
    assert profile in PROFILES
    if torch.cuda.mem_get_info()[0]<3000*2**20:
        raise RuntimeError("GPU headroom")
    before,cases,sources=load_suite()
    graph=build_query_graph()
    info("preflight")
    encode_bge_texts(["设备预热"],load_search_settings())
    score_pairs("手册预热",["本机检查"],load_reranker_config())
    original=subjects.resolve
    generate=output.generate_answer

    def resolve(q,names,owned):
        action=original(q,names,owned)
        if trace.get() is not None:
            trace.get().update(extracted=len(names),subject=action[0] if action else "align")
        return action

    async def observe(messages,**options):
        text=await generate(messages,**options)
        if trace.get() is not None:
            trace.get()["raw_marks"]=markers(text)
        return text

    async def ask(i,c):
        current={}
        token=trace.set(current)
        try:
            def grade(result):
                docs=result.get("context_chunks",[])
                a=blind_grade(assess,c,result,sources)
                a.update(check_refs(result["answer"],docs))
                a["model_called"]="raw_marks" in current
                a["raw_bad"]=sum(not 1<=n<=len(docs) for n in current.pop("raw_marks",()))
                a["chosen_count"]=len(result.get("item_names",[]))
                a["subject_route"]=result.get("intent_summary")
                a["citation_count"]=len(result.get("answer_citations",[]))
                a["effective_bad"]=sum(not 1<=k<=(len(docs) or a["citation_count"])
                                       for k in markers(result.get("answer","")))
                a["status_intent"]=result.get("intent_status")
                a["nodes"]=result.get("query_node_trace",[])
                a["has_documents"]=bool(docs)
                a["prebuilt_refs"]=bool(a["citation_count"] and not a["model_called"])
                return a
            r=await run_one(graph,profile,Trial(None,dict(scope=secrets.token_hex(32)),profile,False),
                        i,c["query"],set(c["items"]),4,score_result=grade)
            current.pop("raw_marks",None)
            r.update(current,positive=bool(c["gold"]))
            if "error" in r:
                info(f"error={r['error']} at={r['locations']}")
            info(f"id={i} [subject.resolve]={r.get('subject')} [intent.subject] count={r.get('chosen_count')} "
                 f"[node_query_plan]={r.get('plan')} scope_alarm={r.get('wrong')} refs={r.get('bad_count')}")
            return r
        finally:
            trace.reset(token)

    rows=[]
    try:
        with patch.object(subjects,"resolve",resolve),patch.object(output,"generate_answer",observe):
            for start in range(0,len(cases),4):
                rows.extend(await asyncio.gather(*(ask(i,cases[i]) for i in range(start,min(start+4,len(cases))))))
                if any("error" in r for r in rows):
                    raise ValueError("incomplete batch")
    finally:
        milvus_client.close()
    if before!=active() or len(rows)!=20 or any("error" in r for r in rows):
        raise ValueError("invalid replay")
    summary=totals(rows,set())
    summary.pop("paired")
    path=OUT/(profile+"_"+datetime.now().strftime("%H%M%S_%f")+".json")
    save(path,dict(profile=profile,seal=SEAL,summary=summary,rows=rows))
    info(f"complete {path.name} splits={summary['splits']} bad={summary['invalid']} wrong={summary['wrong']}")


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--profile",default="p26-subject")
    args=cli.parse_args()
    os.environ.update(BGE_M3_DEVICE="cuda:0",RERANKER_DEVICE="cuda:0",BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true",RERANKER_BATCH_SIZE="2",ANSWER_LLM_TEMPERATURE="0")
    execute(lambda:asyncio.run(replay(args.profile)))
