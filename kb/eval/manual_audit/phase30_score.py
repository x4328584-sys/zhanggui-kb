"""同一份逐片打分回放。只改本地相邻分差的豁免线，不重新召回或打分。"""
from dataclasses import replace
from datetime import datetime

from app.query_process.tuning import use_query_profile,PROFILES
from kb.eval.phase25.common import get,save
from .phase29_rank import context,rank,diag,OUT
from .catalog import execute,info,fingerprint

ARMS={"p27-manual":None,"p30-score50":.50,"p30-score60":.60}


def run():
    before,frozen,src,docs,lookup,_=diag.catalog()
    index=diag.make_index(docs.values())
    legacy={c["id"]:c for c in diag.developer_cases()}
    old=get(OUT/"cases.json")
    if fingerprint(frozen)!=get(OUT/"runtime.json")["snapshot"]:
        raise ValueError("backup mismatch")
    rows=[]
    for origin,record in zip(old,diag.records(src,lookup,frozen),strict=True):
        group,code,pool,_,gold,_,case=record
        if (group,code,pool,sorted(gold))!=(origin["group"],origin["code"],origin["pool"],origin["gold"]):
            raise ValueError("pool mismatch")
        query,items=(case["query"],[case["item"]]) if case else (legacy[code]["question"],legacy[code]["item_names"])
        scores=[dict(doc=docs[d["pk"]],score=d["score"]) for d in origin["raw"]["trace"]]
        row=dict(group=group,code=code,gold=sorted(gold))
        for arm,line in ARMS.items():
            if replace(PROFILES["p27-manual"],protect_score=line)!=PROFILES[arm]:
                raise ValueError("multiple variables")
            with use_query_profile(arm):
                selected=rank.select_evidence(scores,query=query,item_names=items)
                kept=[dict(r["doc"],score=r["score"],rerank_score=r["score"]) for r in selected]
                view=context(kept,query,items,index,gold)
                if line is None and any(view[k]!=origin["raw"][k] for k in view):
                    raise ValueError("selection mismatch")
                if len(kept)>5:
                    raise ValueError("cap")
                row[arm]=view
        rows.append(row)
        if len(rows)%20==0:
            info(f"rank {len(rows)}/94")
    if len(rows)!=94 or diag.active()!=before:
        raise ValueError("source drift")
    summary={}
    for arm in ARMS:
        pos=[r for r in rows if r["gold"]]
        stats={k:dict(full=sum(set(r["gold"])<=set(r[arm][k]) for r in pos),
                      sources=sum(len(set(r["gold"])&set(r[arm][k])) for r in pos),
                      count=sum(len(r[arm][k]) for r in rows),
                      lost=sum(len(set(r["gold"])&set(r["p27-manual"][k])-set(r[arm][k])) for r in pos),
                      neg=sum(bool(r[arm][k]) for r in rows if not r["gold"])) for k in ("kept","final")}
        summary[arm]=stats
    save(OUT.parent/"p30_20261219"/("score_"+datetime.now().strftime("%H%M%S")+".json"),
         dict(verified=True,frozen=fingerprint(old),summary=summary,rows=rows))
    info(f"done {summary}")


if __name__=="__main__":
    execute(run)
