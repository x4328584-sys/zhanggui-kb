"""在现有生效目录上重放开发集。只保存计数与题号，不写客户历史或个人记忆。"""
import argparse
import asyncio
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from app.query_process.agent.nodes.node_search_embedding import load_search_settings
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.dialogue.understanding import understand_turn
from app.query_process.tuning import use_query_profile
from kb.eval.phase25.accept import measure_sources
from kb.eval.phase25.answers import judge
from kb.eval.phase25.common import (developer_cases,execute,log,save,require,targets,source_key,
                                   snapshot,VersionRegistry,fingerprint,match_evidence)
from kb.eval.phase25.runtime import device_setup, ask
from kb.milvus_client import milvus_client
from kb.milvus_filters import build_milvus_string_in_filter
from kb.query_process.main_graph import build_query_graph

PROFILES = ("p26-original","p26-subject")
DIFFICULT = ("P02","P04","X01","X02","X04","N02","N04","D03","M06","P01","L03","X03")


async def compare(cases):
    limit = asyncio.Semaphore(3)
    rows = []
    async def run(case):
        async with limit:
            q = case["question"]
            expected = targets([case])
            result = {"id":case["id"],"positive":bool(case["evidence"])}
            u = await understand_turn(q,[],{})
            async def same(*_):
                return deepcopy(u)
            for profile in PROFILES:
                with use_query_profile(profile):
                    r = await process_dialogue_turn(q,[],{},uuid4().hex,understand=same)
                actual = set(r.get("item_names",[]))
                result[profile] = ("ask" if r.get("answer") else "correct" if actual==expected
                                   else "other" if actual else "open")
            rows.append(result)
            if len(rows)%5==0:
                log("同份意图复核",len(rows),"/",len(cases))
    await asyncio.gather(*(run(c) for c in cases))
    positives = [r for r in rows if r["positive"]]
    old,new = PROFILES
    return dict(total=len(rows),positive=len(positives),
                counts={p:{k:sum(r[p]==k for r in positives) for k in ("correct","ask","other","open")}
                        for p in PROFILES},
                gains=sorted(r["id"] for r in positives if r[old]!="correct" and r[new]=="correct"),
                losses=sorted(r["id"] for r in positives if r[old]=="correct" and r[new]!="correct"),
                rows=sorted(rows,key=lambda r:r["id"]))


def readback(cases,settings,reg):
    client = milvus_client.get_client(settings)
    keys = {source_key(e) for c in cases for e in c["evidence"]}
    ids = sorted({chunk for _,chunk in keys})
    with reg.search_filter() as active:
        expr = build_milvus_string_in_filter("source_chunk_id",ids)
        rows = client.query(settings.milvus_chunk_collection, filter=f"({expr}) and ({active})",
                            output_fields=["pk","item_name","source_chunk_id","content"],limit=8000,
                            timeout=settings.timeout)
    require(match_evidence(cases,rows)==len(keys),"引文未逐条匹配")
    return {r["pk"]:source_key(r) for r in rows if source_key(r) in keys}


async def pipeline(cases,settings,reg,folder):
    gold = readback(cases,settings,reg)
    graph = build_query_graph()
    rows = []
    for c in cases:
        result,_ = await ask(graph,c["question"],"p26-subject")
        row = {"id":c["id"],"status":result["answer_status"]}
        if c["evidence"]:
            row.update(measure_sources(c,result,gold))
        row["mode"] = result.get("query_plan",{}).get("mode","")
        row["in_scope"] = bool(result.get("context_chunks")) and all(
            r["item_name"] in targets([c]) for r in result["context_chunks"])
        if row["status"]!="needs_clarification":
            try:
                try:
                    row["rating"]=await judge(c,result)
                except ValueError:
                    # 只在评分格式不合约定时对同一答案重试，不能因分数不理想而重新生成。
                    row["judge_retry"]=True
                    row["rating"]=await judge(c,result)
            except Exception as err:
                row["judge_error"]=type(err).__name__
        rows.append(row)
        log("完整主图",len(rows),len(cases),c["id"],row["status"],"证据齐全",row.get("complete"))
        save(folder/"graph.partial.json",rows)
    return dict(total=len(rows),confirmed=sum(r.get("confirmed",0) for r in rows),
                complete=sum(r.get("complete",0) for r in rows),rows=rows)


async def main(args):
    device_setup("cpu")
    settings=load_search_settings()
    require(settings.bge_device=="cpu","只允许在隔离 CPU 进程中执行")
    reg=VersionRegistry(settings)
    versions=snapshot(reg)
    dev=developer_cases()
    log("生效手册",len(versions),"开发题",len(dev))
    if args.mode=="scope":
        result=await compare(dev)
    else:
        cases=[c for qid in args.ids.split(",") for c in dev if c["id"]==qid]
        require(len(cases)==len(args.ids.split(",")),"请检查开发题编号")
        result=await pipeline(cases,settings,reg,args.output)
    require(versions==snapshot(reg),"运行中发生目录重发")
    result.update(versions=fingerprint(versions),items=len(versions),cases=fingerprint(dev))
    save(args.output/(args.mode+".json"),result)
    log("完成",args.mode,result.get("counts",result.get("complete")))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=("scope","graph"))
    parser.add_argument("--ids",default=",".join(DIFFICULT))
    parser.add_argument("--output",type=Path,default=Path("outputs/retrieval_eval/manual_rag"))
    args=parser.parse_args()
    execute(lambda:asyncio.run(main(args)))
