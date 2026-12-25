"""只读回放既有 20+3 组证据，分别隔离表格和步骤阅读视图的影响。"""
import argparse
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
from unittest.mock import patch

from .catalog import active,execute,info
from .phase28_fixed import (ANSWER,AUDIT,LOCK,MULTI,NEW,OUT as PREVIOUS,ROOT,failure,
                            generate,load_suite,make_state,replay_rows,restore,verify_docs)
from .phase29_run import code_stamp
from kb.eval.phase25.common import get,save

OUT=ROOT/"p29_answer_20261219"
HISTORIC=PREVIOUS/"fixed_20261219_114351_458744.json"
ARMS=(ANSWER,"p29-table","p29-steps")


def frozen_fetch(cases,frozen,catalog,collection):
    """封闭白名单。仅提供上次已选证据，绝不从文档库新取邻居。"""
    from app.query_process.manual_context import _key
    lookup={}
    for c in cases:
        ids=frozen[c["id"]][NEW]["ids"]
        for doc in restore([dict(pk=n,score=0.) for n in ids],catalog[c["version"]],NEW,collection):
            doc["context_truncated"]=False
            lookup[doc["evidence_id"]]=doc
    def fetch(wanted):
        return [d for d in lookup.values() if d["metadata"]["index"] in wanted.get(_key(d),())]
    return fetch


def stamp():
    from app.query_process.agent.prompts import answer_tables,answer_steps
    files=[Path(__file__),Path(answer_tables.__file__),Path(answer_steps.__file__),
           *(Path(__file__).with_name(name+".py") for name in
             ("phase28_fixed","validate_answers","verify_markers"))]
    return {**code_stamp(),**{f.name:sha256(f.read_bytes()).hexdigest() for f in files}}


def preflight(groups,frozen,catalog,collection):
    from app.query_process.agent.nodes.node_answer_output import select_answer_documents,build_answer_prompt
    from app.query_process.tuning import use_query_profile
    history=get(HISTORIC)
    if not history["verified"]:
        raise ValueError("unverified prior")
    old={r["code"]:r for r in history["rows"] if r["profile"]==ANSWER}
    changed={p:[] for p in ARMS[1:]}
    for group in groups:
        code="+".join(c["id"] for c in group)
        state=make_state(group,frozen,catalog,collection)
        with use_query_profile(ANSWER):
            docs=select_answer_documents(state)
            verify_docs(group,frozen,catalog,docs)
            reference=build_answer_prompt(state,docs)
        metrics=dict(documents=len(docs),chars=sum(len(d["text"])+len(d.get("section_path","")) for d in docs),
                     neighbors=sum("neighbor_of" in d for d in docs),headings=sum("section_path" in d for d in docs))
        if any(old[code][k]!=v for k,v in metrics.items()):
            raise ValueError("legacy evidence drift "+code)
        for arm in ARMS[1:]:
            with use_query_profile(arm):
                if build_answer_prompt(state,docs)!=reference:
                    changed[arm].append(code)
    return changed


def summary(rows,changed):
    out={}
    for p in ARMS:
        subset=[r for r in rows if r["profile"]==p]
        scores=Counter()
        for r in subset:
            for k in ("strict","key_phrases","all_sources_cited","gap_without_value","all_items_cited",
                      "neighbor_cited","invalid_marker","prompt_tokens","completion_tokens","prompt_chars"):
                scores[k]+=int(r.get(k) or 0)
            if "judge" in r:
                scores["judged"]+=1
                for k in ("complete","unsupported","citations"):
                    scores["judge_"+k]+=int(r["judge"][k] or 0)
        affected={a:[r["code"] for r in subset if r.get("strict") and r["code"] in changed[a]]
                  for a in ARMS[1:]}
        out[p]=dict(totals=dict(scores),affected_strict=affected,
                    strict_misses=[r["code"] for r in subset if r.get("strict") is False])
    return out


async def run(args):
    os.environ["ANSWER_LLM_TEMPERATURE"]="0"
    from app.lm.answer_utils import load_answer_config
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.query_process.tuning import PROFILES
    for arm,key in zip(ARMS[1:],("table_kv","adjacent_steps"),strict=True):
        if replace(PROFILES[ANSWER],**{key:True})!=PROFILES[arm]:
            raise ValueError("multiple variables")
    before,cases,catalog=load_suite(AUDIT)
    config=load_answer_config()
    if config.temperature!=0:
        raise ValueError("temperature drift")
    collection=load_search_settings().milvus_chunk_collection
    frozen=replay_rows(cases)
    items={c["id"]:c for c in cases}
    groups=[(c,) for c in cases]+[tuple(items[k] for k in group) for group in MULTI]
    path=OUT/("views_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f")+".json")
    report=dict(verified=False,seal=LOCK,code=stamp(),model=config.model,temperature=config.temperature,
                prior=HISTORIC.name,rows=[],errors=[])

    async def one(index,group):
        code="+".join(c["id"] for c in group)
        i=index%len(ARMS)
        try:
            results=await asyncio.gather(*(generate(group,frozen,catalog,collection,p)
                                           for p in ARMS[i:]+ARMS[:i]),return_exceptions=True)
            for result in results:
                if isinstance(result,Exception):
                    raise result
                if result[1]!=results[0][1] or result[0].get("neighbor_error"):
                    raise ValueError("source drift")
            report["rows"].extend(r[0] for r in results)
        except Exception as exc:
            report["errors"].append(dict(code=code,**failure(exc)))

    with patch("app.query_process.manual_context._fetch",new=frozen_fetch(cases,frozen,catalog,collection)):
        changed=preflight(groups,frozen,catalog,collection)
        info("changed prompts "+str({k:len(v) for k,v in changed.items()}))
        if args.check_only:
            return
        report["changed"]=changed
        save(path,report)
        for start in range(0,len(groups),2):
            await asyncio.gather(*(one(i,groups[i]) for i in range(start,min(start+2,len(groups)))))
            save(path,report)
            info(f"n={len(report['rows'])} errors={len(report['errors'])}")
            if report["errors"]:
                raise RuntimeError("failed comparison")
    if len(report["rows"])!=len(groups)*3 or active()!=before or stamp()!=report["code"]:
        raise RuntimeError("incomplete or changed")
    report["summary"]=summary(report["rows"],changed)
    report["verified"]=True
    save(path,report)
    info("isolated view comparison complete "+path.name)


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("--check-only",action="store_true")
    execute(lambda:asyncio.run(run(cli.parse_args())))
