"""P29 固定手册正负例对照。仅 CLI 内存回放，不存答案，不改线上配置。"""
import argparse
import asyncio
from collections import Counter
from datetime import datetime
from hashlib import sha256
import math
import os
from pathlib import Path
from time import perf_counter_ns
from types import SimpleNamespace
from unittest.mock import patch

from kb.eval.phase25.common import save
from .catalog import active, execute, info
from .gpu_preview import ROOT, failure
from .phase29_pairs import grade, load_pairs
from .validate_answers import restore

OUT = ROOT/"p29_pairs_20261219"
PROFILES = ("p26-subject","p27-manual","p28-answer")
KINDS = ("positive","negative")


def code_stamp():
    project = ROOT.parents[1]
    files = [Path(__file__), Path(__file__).with_name("phase29_pairs.py"),
             Path(__file__).with_name("phase28_blind.py"),
             project/"app/query_process/numeric_audit.py",
             project/"app/query_process/agent/nodes/node_answer_output.py",
             project/"app/query_process/agent/prompts/manual_reading.py",
             project/"app/query_process/agent/prompts/answer.py",
             project/"app/query_process/tuning.py", project/"app/lm/answer_utils.py"]
    return {p.name:sha256(p.read_bytes()).hexdigest() for p in files}


def summarize(rows, rounds):
    expected = {(r,p,k,f"N{i:02}") for r in range(1,rounds+1)
                for p in PROFILES for k in KINDS for i in range(1,11)}
    if len(rows)!=len(expected) or {(d["round"],d["profile"],d["kind"],d["id"]) for d in rows}!=expected:
        raise ValueError("incomplete or duplicate rows")
    results = {}
    for p in PROFILES:
        results[p] = {}
        for k in KINDS:
            group = [d for d in rows if d["profile"]==p and d["kind"]==k]
            counts = Counter(d["id"] for d in group if d["score"]["passed"])
            risk = Counter(d["id"] for d in group if d["score"]["same_unit"])
            results[p][k] = dict(
                n=len(group), passed_by_round=[sum(d["score"]["passed"] for d in group if d["round"]==r)
                                              for r in range(1,rounds+1)],
                all_rounds_pass=sum(n==rounds for n in counts.values()),
                any_same_unit=len(risk),all_rounds_same_unit=sum(n==rounds for n in risk.values()),
                totals={field:sum(d["score"][field] for d in group) for field in group[0]["score"]},
                audit=dict(Counter(d["audit"]["status"] for d in group)),
                passed_audit=dict(Counter(d["audit"]["status"] for d in group if d["score"]["passed"])),
                failed_audit=dict(Counter(d["audit"]["status"] for d in group if not d["score"]["passed"])))
    t = sorted(d["audit_ms"] for d in rows)
    return dict(profiles=results,audit_ms=dict(n=len(t),p50=t[math.ceil(.5*len(t))-1],
                p95=t[math.ceil(.95*len(t))-1],maximum=t[-1]))


async def trial(case, kind, profile, source, collection):
    from app.query_process.agent.nodes.node_answer_output import node_answer_output
    from app.query_process.numeric_audit import audit_answer
    from app.query_process.tuning import use_query_profile
    from kb.query_process.context import QueryContext
    q = case["item"]+"，"+case[kind]
    docs = restore([dict(pk=r["pk"],score=1.0) for r in case["refs"]],source,"p27-manual",collection)
    state = dict(original_query=q,rewritten_query=q,item_names=[case["item"]],
                 chat_history=[],reranked_docs=docs,is_stream=True)
    parts = []
    async def emit(event,payload):
        if event=="delta":
            parts.append(payload["text"])
    ctx = QueryContext(emit=emit,history_store=None,allow_web_search=False,defer_answer_persistence=True)
    with use_query_profile(profile):
        res = await node_answer_output(state,SimpleNamespace(context=ctx))
    final = res["context_chunks"]
    answer = res["answer"]
    if (res["answer_status"]!="generated" or res["history_assistant_saved"] or "".join(parts)!=answer
            or [d["evidence_id"] for d in docs]!=[d["evidence_id"] for d in res["answer_citations"]]
            or [(d["pk"],d["text"]) for d in final]!=[(d["pk"],source[d["pk"]]["content"].strip()) for d in docs]):
        raise ValueError("evidence, stream or history changed")
    score = grade(case,kind,answer,len(final))
    start = perf_counter_ns()
    audit = audit_answer(q,answer,final,single_attribute=True)
    elapsed = (perf_counter_ns()-start)/1e6
    return dict(score=score,audit={k:audit[k] for k in ("status","numeric_count","reasons",
                "uncited_count","supported_count","review_count","unsupported_count")},
                audit_ms=round(elapsed,4),sources=len(final))


async def run(rounds):
    os.environ["ANSWER_LLM_TEMPERATURE"] = "0"
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.lm.answer_utils import load_answer_config
    from app.query_process.numeric_audit import audit_answer
    info("pair verification started")
    before,pairs,corpus,seal = load_pairs()
    stamps = code_stamp()
    config = load_answer_config()
    if config.temperature!=0:
        raise ValueError("temperature drift")
    collection = load_search_settings().milvus_chunk_collection
    path = OUT/("paired_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    report = dict(verified=False,seal=seal,code=stamps,rounds=rounds,model=config.model,
                  temperature=config.temperature,rows=[],errors=[])
    save(path,report)
    info(f"frozen pairs={len(pairs)} rounds={rounds} file={path.name}")
    audit_answer("额定功率是多少？","额定功率 5 W [1]。",[dict(text="额定功率 5 W")],single_attribute=True)
    async def one(r,c,k,p):
        key = dict(round=r,id=c["id"],kind=k,profile=p)
        try:
            data = await trial(c,k,p,corpus[c["version"]],collection)
            report["rows"].append({**key,**data})
        except Exception as exc:
            report["errors"].append({**key,**failure(exc)})
    # 独立进程内禁用额外邻片查询。三版共享原文、顺序和证据编号，保留各自的提示视图。
    with patch("app.query_process.manual_context._fetch",return_value=[]):
        for r in range(1,rounds+1):
            for i,c in enumerate(pairs):
                order = list(PROFILES)
                if (i+r)%2:
                    order.reverse()
                for k in (KINDS if (i+r)%2 else KINDS[::-1]):
                    await asyncio.gather(*(one(r,c,k,p) for p in order))
                save(path,report)
                info(f"round={r} pairs={i+1} generations={len(report['rows'])} errors={len(report['errors'])}")
                if len(report["errors"])>=3:
                    raise RuntimeError("repeated generation failures")
    if report["errors"] or active()!=before or stamps!=code_stamp():
        raise RuntimeError("incomplete or changed experiment")
    report["summary"] = summarize(report["rows"],rounds)
    report["verified"] = True
    save(path,report)
    info(f"fixed pair verification finished path={path.name}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, choices=[1,2,3], default=2)
    args = parser.parse_args()
    asyncio.run(run(args.rounds))


if __name__=="__main__":
    execute(main)
