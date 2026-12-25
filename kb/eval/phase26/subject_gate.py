"""复核 p26 的新增选择分支。不拿目录规则的模拟结果冒充主体表或问答命中。"""
import asyncio
from collections import Counter
from datetime import datetime

from app.query_process.dialogue.subjects import choose
from app.query_process.dialogue.understanding import load_intent_config, understand_turn
from app.query_process.dialogue.engine import MIN_INTENT_CONFIDENCE
from app.query_process.agent.nodes.node_search_embedding import load_search_settings
from kb.eval.phase25.common import (LAB, DATA, developer_cases, execute, fingerprint, get, log,
                                     require, save, snapshot, VersionRegistry, targets)


def probes(catalog):
    a,b = "华为显示器 B3-241H","华为平板 C3"
    require({a,b}<=set(catalog),"开发样例目录有变化")
    q="我家那台显示器怎么安装底座？"
    yes=("我在用"+a,True)
    probes = [
        ("active",q,[yes],a),
        ("explicit",b+"怎么截屏？",[yes],b),
        ("not_recalled",q,[(yes[0],False)],None),
        ("unknown",q,[],None),
        ("other_user",q,[("我买了"+b,True)],None),
        ("uncertain",q,[yes,("我买了另外一台显示器",False)],None),
        ("other_brand","我之前的联想显示器怎么安装？",[yes],None),
        ("category","显示器怎么安装？",[yes],None),
        ("short","C3 怎么截屏？",[yes],None),
        ("longer",b+"X 如何截屏？",[yes],None),
        ("different",a+"和"+b+"分别怎么使用？",[yes],None),
        ("negated","我家那台显示器不是"+a+"，怎么安装？",[yes],None),
        ("just_bought",q,[("我刚买了"+a,True)],a),
        ("now_using",q,[("我现在在用"+a,True)],a),
        ("using_is",q,[("我在用的是"+a,True)],a),
    ]
    results = {}
    for key,query,owned,target in probes:
        kind,names=choose(query,[],catalog,owned) or ("delegate",[])
        selected = names if kind in ("explicit","owned") else []
        results[key]=dict(kind=kind,match=selected==([target] if target else []),
                          incorrect_auto=bool(selected and selected!=[target]))
    return results


async def main():
    reg=VersionRegistry(load_search_settings())
    catalog=snapshot(reg)
    require(fingerprint(catalog)==get(DATA/"retrieval_baseline.json")["versions_sha256"],"目录版本有变化")
    cases=developer_cases()
    require(load_intent_config().temperature==0,"意图温度不为零")
    start=datetime.now()
    path=LAB.parent/("phase26_subject_"+start.strftime("%Y%m%d_%H%M%S_%f"))/"gate.json"
    guards=probes(catalog)
    log("新增选择分支，开发题",len(cases),"目录条数",len(catalog),"设备探针",len(guards))
    rows=[]
    sem=asyncio.Semaphore(5)
    async def trial(c):
        async with sem:
            try:
                u=await understand_turn(c["question"],[],{})
                allowed=u["intent"] in {"knowledge_query","product_query"} and u["confidence"]>=MIN_INTENT_CONFIDENCE
                decision=choose(c["question"],u["item_names"],catalog) if allowed else None
                kind,names=decision or ("delegate",[])
                expected=targets([c])
                rows.append(dict(id=c["id"],branch=kind,
                        llm_exact=set(u["item_names"])==expected,
                        wrong_auto=kind in ("explicit","owned") and set(names)!=expected))
            except Exception as exc:
                rows.append(dict(id=c["id"],branch="error",error=type(exc).__name__))
            if len(rows)%10==0:
                log("主体进度",len(rows),"/",len(cases))
    await asyncio.gather(*(trial(c) for c in cases))
    require(snapshot(reg)==catalog,"测量期间目录变化")
    summary=dict(branches=dict(Counter(r["branch"] for r in rows)),llm_exact=sum(r.get("llm_exact",0) for r in rows),
                 wrong_auto=sum(r.get("wrong_auto",0) for r in rows),
                 probes_ok=sum(r["match"] for r in guards.values()),
                 probes_wrong=sum(r["incorrect_auto"] for r in guards.values()))
    save(path,dict(scope="precheck_only",profile="p26-subject",seconds=(datetime.now()-start).total_seconds(),
                   summary=summary,rows=sorted(rows,key=lambda x:x["id"]),probes=guards))
    log("完成",summary,path)


if __name__=="__main__":
    execute(lambda:asyncio.run(main()))
