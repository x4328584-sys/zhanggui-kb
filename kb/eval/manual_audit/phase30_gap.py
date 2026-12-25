"""只改多问分项提示。读取 P29 固定原证据，V2/V3 同批对照，三轮共 60 次生成。"""
import argparse
import asyncio
from dataclasses import replace
from datetime import datetime
import os
from unittest.mock import patch

from .phase29_answer_gap import load_pairs,multi,stamp
from .catalog import ROOT,active,execute,info
from kb.eval.phase25.common import save
from app.query_process.tuning import PROFILES

ARMS=("p29-gap","p30-gap")
SHORT="""
多问逐行查证。每项先在原文中找到该指标的名称或明确同义表达，再读取它对应的数值。
原文若只有别的对象、测量方法或工作状态的数值，缺少所问限定条件，该行必须写“当前手册资料未说明该项。”
对有明确证据的行，保留限定词、原数值及单位和来源角标。不要让某一行的判断影响另一行。
"""


BOUNDARY=SHORT+"""
必须逐项核对限定词是否有原文依据，不能自行补全。特别注意“流程能输出什么”和“器件本身具有什么能力”是两个独立指标。
如果只记录某工作模式、软件或接口下能达到的上限，不能据此回答硬件本身的固有指标，即使两者量纲相同也只能对后者说明缺口。
"""


async def run(compact, boundary=False):
    from app.query_process.agent.prompts import answer_gap
    from hashlib import sha256
    from app.lm.answer_utils import load_answer_config
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    base,variant=ARMS
    if replace(PROFILES[base],partial_gap=True)!=PROFILES[variant]:
        raise ValueError("multiple variables")
    before,pairs,corpus,seal=load_pairs()
    conf=load_answer_config()
    if conf.temperature!=0 or len(pairs)!=10:
        raise ValueError("input drift")
    collection=load_search_settings().milvus_chunk_collection
    frozen=stamp()
    rows=[]
    async def ask(c,p,n):
        output=await multi(c,p,corpus[c["version"]],collection)
        return dict(id=c["id"],profile=p,round=n,**output)
    rule=BOUNDARY if boundary else SHORT if compact else answer_gap.PARTIAL_GAP
    with patch("app.query_process.manual_context._fetch",return_value=[]),patch.object(answer_gap,"PARTIAL_GAP",rule):
        for n in range(1,4):
            for i in range(0,10,2):
                order=ARMS if (i//2+n)%2 else ARMS[::-1]
                rows.extend(await asyncio.gather(*(ask(c,p,n) for c in pairs[i:i+2] for p in order)))
                info(f"round={n} completed={len(rows)}/60")
    if frozen!=stamp() or before!=active() or len(rows)!=60:
        raise ValueError("source or code changed")
    totals={p:{k:sum(r["score"][k] for r in rows if r["profile"]==p)
               for k in ("passed","positive","negative","invalid_marker")} for p in ARMS}
    tag="boundary" if boundary else "compact" if compact else "partial"
    save(ROOT/"outputs/retrieval_eval/p30_20261219"/(tag+"_"+datetime.now().strftime("%H%M%S")+".json"),
         dict(verified=True,seal=seal,model=conf.model,code=frozen,summary=totals,rows=rows,
              variant=tag,rule_sha256=sha256(rule.encode()).hexdigest()))
    info(f"summary={totals}")


if __name__=="__main__":
    os.environ["ANSWER_LLM_TEMPERATURE"]="0"
    cli=argparse.ArgumentParser()
    group=cli.add_mutually_exclusive_group()
    group.add_argument("--compact",action="store_true")
    group.add_argument("--boundary",action="store_true")
    args=cli.parse_args()
    execute(lambda:asyncio.run(run(args.compact,args.boundary)))
