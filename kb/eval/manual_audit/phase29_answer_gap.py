"""P29 缺口提示单变量回放。只读取固定原文，进程内禁用邻片查询和历史写入。"""
import asyncio
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
import re
from types import SimpleNamespace
import unicodedata
from unittest.mock import patch

from .catalog import active,execute,info
from .gpu_preview import ROOT,failure
from .phase29_pairs import grade,load_pairs
from .phase29_run import trial, code_stamp
from .validate_answers import restore
from kb.eval.phase25.common import get,save

BASE, GAP = "p28-answer","p29-gap"
OUT = ROOT/"p29_answer_20261219"
KINDS = ("positive","negative","partial")
_TAG = re.compile(r"(?m)^[ \t#>*\-]*(?:[（(【\[]?)(甲|乙)(?:[）)】\]]?)[ \t*]*[：:、.\- ]+[ \t*]*")


def split_grade(c,answer,count,positive_first):
    """只认可以定位到分项的答案。两项分别复用封存的正负评分。"""
    body = unicodedata.normalize("NFKC",answer)
    labels = list(_TAG.finditer(body))
    tagged = [m[1] for m in labels]==["甲","乙"] and not body[:labels[0].start()].strip()
    parts = (body[labels[0].end():labels[1].start()],body[labels[1].end():]) if tagged else ("","")
    good,bad = parts if positive_first else parts[::-1]
    yes = grade(c,"positive",good,count)
    no = grade(c,"negative",bad,count)
    return dict(passed=tagged and yes["passed"] and no["passed"],tagged=tagged,
                positive=bool(tagged and yes["passed"]),negative=bool(tagged and no["passed"]),
                same_unit=no["same_unit"],any_unit=no["any_unit"],gap=no["gap"],
                invalid_marker=grade(c,"positive",body,count)["invalid_marker"])


def multi_question(c):
    first = int(c["id"][1:])%2==1
    a,b = (c["positive"],c["negative"]) if first else (c["negative"],c["positive"])
    return c["item"]+"。请只用两行回答，行首分别写“甲：”和“乙：”。\n甲："+a+"\n乙："+b,first


async def multi(c,profile,source,collection):
    from app.query_process.agent.nodes.node_answer_output import node_answer_output
    from app.query_process.tuning import use_query_profile
    from kb.query_process.context import QueryContext
    from app.query_process.numeric_audit import audit_answer
    q,first = multi_question(c)
    docs=restore([dict(pk=r["pk"],score=1.) for r in c["refs"]],source,"p27-manual",collection)
    state=dict(original_query=q,rewritten_query=q,item_names=[c["item"]],chat_history=[],
               reranked_docs=docs,is_stream=True)
    parts=[]
    async def emit(event,payload):
        if event=="delta":
            parts.append(payload["text"])
    ctx=QueryContext(emit=emit,history_store=None,allow_web_search=False,defer_answer_persistence=True)
    with use_query_profile(profile):
        result=await node_answer_output(state,SimpleNamespace(context=ctx))
    final=result["context_chunks"]
    answer=result["answer"]
    if (result["answer_status"]!="generated" or result["history_assistant_saved"] or "".join(parts)!=answer
            or [d["evidence_id"] for d in docs]!=[d["evidence_id"] for d in result["answer_citations"]]
            or [(d["pk"],d["text"]) for d in final]!=[(d["pk"],source[d["pk"]]["content"].strip()) for d in docs]):
        raise ValueError("stream or source mismatch")
    score=split_grade(c,answer,len(final),first)
    audit=audit_answer(q,answer,final,single_attribute=False)
    return dict(score=score,audit={k:audit[k] for k in ("status","numeric_count","reasons")},
                sources=len(final),positive_first=first)


def summarize(rows):
    out={}
    for p in (BASE,GAP):
        groups={}
        for kind in KINDS:
            batch=[r for r in rows if r["profile"]==p and r["kind"]==kind]
            checks=Counter(r["id"] for r in batch if r["score"]["passed"])
            groups[kind]=dict(n=len(batch),per_round=[
                sum(r["score"]["passed"] for r in batch if r["round"]==i) for i in (1,2,3)],
                stable=sum(n==3 for n in checks.values()),
                totals={k:sum(r["score"][k] for r in batch) for k in batch[0]["score"]} if batch else {},
                audit=dict(Counter(r["audit"]["status"] for r in batch)))
        out[p]=groups
    return out


def stamp():
    from app.query_process.agent.prompts import answer_gap
    files = [Path(__file__),Path(answer_gap.__file__),Path(__file__).with_name("phase29_run.py")]
    return {**code_stamp(),**{f.name:sha256(f.read_bytes()).hexdigest() for f in files}}


def reuse_baseline(path,report,pairs):
    prior=get(path)
    if (not prior["verified"] or prior["errors"] or
            any(prior[k]!=report[k] for k in ("model","seal","rounds","temperature")) or
            any(prior["code"].get(k)!=v for k,v in report["code"].items()
                if k not in ("phase29_answer_gap.py","answer_gap.py"))):
        raise ValueError("incompatible baseline")
    base=[r for r in prior["rows"] if r["profile"]==BASE]
    if len(base)!=90 or {(r["round"],r["id"],r["kind"]) for r in base}!={
            (n,c["id"],k) for n in (1,2,3) for c in pairs for k in KINDS}:
        raise ValueError("incomplete baseline")
    report.update(base_file=path.name,base_hash=sha256(path.read_bytes()).hexdigest(),rows=base)


async def run(args):
    os.environ["ANSWER_LLM_TEMPERATURE"]="0"
    from app.lm.answer_utils import load_answer_config
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.query_process.tuning import PROFILES
    from dataclasses import replace
    if replace(PROFILES[BASE],gap_only=True)!=PROFILES[GAP]:
        raise ValueError("multiple variables")
    before,pairs,corpus,seal=load_pairs()
    config=load_answer_config()
    if config.temperature!=0:
        raise ValueError("temperature drift")
    collection=load_search_settings().milvus_chunk_collection
    path=OUT/("gap_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    report=dict(verified=False,seal=seal,code=stamp(),model=config.model,rounds=3,
                temperature=config.temperature,rows=[],errors=[],variant=args.variant)
    if args.reuse_base:
        reuse_baseline(args.reuse_base,report,pairs)
    save(path,report)
    info(f"frozen gap replay pairs={len(pairs)} file={path.name}")
    async def one(r,c,kind,profile):
        key=dict(id=c["id"],round=r,profile=profile,kind=kind)
        try:
            source=corpus[c["version"]]
            data=await (multi(c,profile,source,collection) if kind=="partial" else
                        trial(c,kind,profile,source,collection))
            report["rows"].append({**key,**data})
        except Exception as exc:
            report["errors"].append({**key,**failure(exc)})
    from app.query_process.agent.prompts import answer_gap
    rule=answer_gap.GAP_V1 if args.variant=="v1" else answer_gap.GAP_ONLY
    with patch("app.query_process.manual_context._fetch",return_value=[]), patch.object(answer_gap,"GAP_ONLY",rule):
        for r in (1,2,3):
            step=2 if args.reuse_base else 1
            for i in range(0,len(pairs),step):
                order=(BASE,GAP) if (r+i)%2 else (GAP,BASE)
                if args.reuse_base:
                    order=(GAP,)
                await asyncio.gather(*(one(r,c,k,p) for c in pairs[i:i+step] for k in KINDS for p in order))
                save(path,report)
                info(f"r={r} n={len(report['rows'])} errors={len(report['errors'])}")
                if len(report["errors"])>=3:
                    raise RuntimeError("repeated failures")
    if (report["errors"] or len(report["rows"])!=180 or active()!=before or stamp()!=report["code"]):
        raise RuntimeError("incomplete or changed")
    report["summary"]=summarize(report["rows"])
    report["verified"]=True
    save(path,report)
    info(f"fixed gap replay complete file={path.name}")


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--reuse-base",type=Path)
    cli.add_argument("--variant",choices=("v1","v2"),default="v2")
    execute(lambda:asyncio.run(run(cli.parse_args())))
