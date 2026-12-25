"""P30 独立同题比较，只落盘汇总。先校验与封存，正式运行后拒绝重用。"""
import argparse
import asyncio
from datetime import datetime
import json
import os
import random
import secrets
from time import monotonic

from .catalog import active,execute,info
from .gpu_preview import Trial,SCREEN
from .phase30_holdout import ARMS,OUT,stamp,read,verify
from .phase30_judge import grade,summarize,decision
from kb.eval.phase25.common import save
from app.query_process.tuning import use_query_profile
from app.query_process.agent.nodes.node_search_embedding import search_observer,load_search_settings
from app.recommendation.cards import load_cards

LOCK=OUT/"seal.json"
START=OUT/"started.json"
RESULT=OUT/"result.json"


def exclusive(path,value):
    with path.open("x",encoding="utf8") as file:
        json.dump(value,file,indent=2,ensure_ascii=False)


def model_config():
    from app.lm.answer_utils import load_answer_config
    from app.query_process.dialogue.understanding import load_intent_config
    from app.query_process.query_planning import load_query_plan_config
    from app.lm.reranker_utils import load_reranker_config
    settings=load_search_settings()
    rank=load_reranker_config()
    if settings.bge_device!="cuda:0" or rank.device!="cuda:0":
        raise ValueError("devices")
    config={key:dict(name=s.model,temperature=s.temperature) for key,s in (
        ("intent",load_intent_config()),("plan",load_query_plan_config()),("answer",load_answer_config()))}
    if config["intent"]["temperature"] or config["answer"]["temperature"]:
        raise ValueError("temperature")
    return dict(device="cuda:0",fp16=True,batch=2,width=4,models=config)


def cards_for(cases):
    result={}
    for c in cases:
        if c["kind"]=="buy":
            table={f"milvus:{s['pk']}":card["name"] for card in load_cards(c["category"]) for s in card["specs"]}
            if not table:
                raise ValueError("missing catalog")
            result[c["category"]]=table
    return result


async def ask(graph,profile,question):
    calls=[]
    def observe(direction,names,query):
        calls.append((direction,tuple(names),query))
    token=search_observer.set(observe)
    try:
        trial=Trial(None,dict(scope=secrets.token_hex(32)),profile,False)
        with use_query_profile(profile):
            result=await trial.ask(graph,question)
        if result.get("history_assistant_saved") or result.get("history_user_saved"):
            raise RuntimeError("persistent history enabled")
        return result,calls
    finally:
        search_observer.reset(token)


async def run(mode):
    from kb.milvus_client import milvus_client
    from kb.query_process.main_graph import build_query_graph
    import torch
    frozen,before,cases=verify()
    frozen["config"]=model_config()
    cards=cards_for(cases)
    if mode=="seal":
        exclusive(LOCK,frozen)
        info(f"sealed count={len(cases)} versions_excluded={frozen['old_versions']} sha256={frozen['stamp']}")
        return
    if read(LOCK)!=frozen or START.exists() or RESULT.exists():
        raise RuntimeError("previous use or drift")
    if torch.cuda.mem_get_info()[0]<3000*2**20:
        raise RuntimeError("GPU not available")
    graph=build_query_graph()
    try:
        info("preflight on historical item")
        for profile in ARMS:
            output,calls=await ask(graph,profile,SCREEN+" 原装支架和底座怎么装在一起？")
            if not calls or set(output.get("item_names",[]))!={SCREEN} or not output.get("context_chunks"):
                raise RuntimeError("preflight scope or connectivity")
        if mode=="check":
            info("graph ready, holdout untouched")
            return
        if stamp()!=frozen["stamp"] or active()!=before or model_config()!=frozen["config"]:
            raise ValueError("preflight drift")
        exclusive(START,dict(started=datetime.now().isoformat(),stamp=frozen["stamp"]))
        output={arm:[None]*len(cases) for arm in ARMS}
        order=list(range(len(cases)))
        random.Random(frozen["question_file"]).shuffle(order)
        start=monotonic()
        done=0
        async def measure(i,p):
            try:
                result,branches=await ask(graph,p,cases[i]["query"])
                return grade(cases[i],result,branches,cards)
            except Exception as exc:
                info(f"trial error type={type(exc).__name__}")
                return dict(error=True,ok=False)
        for counter,offset in enumerate(range(0,len(order),4)):
            batch=order[offset:offset+4]
            for p in (ARMS if counter%2==0 else ARMS[::-1]):
                results=await asyncio.gather(*(measure(i,p) for i in batch))
                for i,row in zip(batch,results,strict=True):
                    output[p][i]=row
                done+=len(batch)
                info(f"completed={done}/64")
        if (read(LOCK)!=frozen or stamp()!=frozen["stamp"] or active()!=before
                or model_config()!=frozen["config"]):
            raise ValueError("drift")
        summary=summarize(cases,output)
        report=dict(stamp=frozen["stamp"],n=len(cases),calls=done,finished=True,
                    elapsed_seconds=round(monotonic()-start,2),
                    summary=summary,decision=decision(summary))
        save(RESULT,report)
        info("sealed evaluation finished, summary only")
    finally:
        milvus_client.close()


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument("mode",choices=["seal","check","run"])
    args=cli.parse_args()
    os.environ.update(BGE_M3_DEVICE="cuda:0",RERANKER_DEVICE="cuda:0",BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true",RERANKER_BATCH_SIZE="2",ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0")
    asyncio.run(run(args.mode))


if __name__=="__main__":
    execute(main)
