"""温度为零时，复用同一轮理解结果评估两种主体确认方法。仅读开发集。"""
import asyncio
from copy import deepcopy
import os
from uuid import uuid4

from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.dialogue.understanding import understand_turn,load_intent_config
from app.query_process.tuning import use_query_profile
from kb.eval.phase25.common import Catalog,developer_cases,execute,log,require,save,targets
from kb.eval.phase25.runtime import device_setup
from .concurrency import OUT


async def main():
    device_setup("cpu")
    config=load_intent_config()
    path=OUT/"subjects.json"
    require(config.temperature==0 and not path.exists(),"意图温度非零或同名报告已存在")
    cat=Catalog()
    tests={c["id"]:c for c in developer_cases() if c["id"] in ("D03","L03")}
    records=[]
    for i in range(5):
        for code,c in tests.items():
            gold=targets([c])
            query=c["question"]
            result=await understand_turn(query,[],{})
            async def same(*_):
                return deepcopy(result)
            rec=dict(code=code,round=i+1,llm_exact=set(result["item_names"])==gold,
                     need=result["needs_clarification"])
            for profile in ("p25-subject","p26-subject"):
                with use_query_profile(profile):
                    r=await process_dialogue_turn(query,[],{},uuid4().hex,understand=same)
                rec[profile]="ask" if r.get("answer") else "exact" if set(r["item_names"])==gold else "other"
            records.append(rec)
            log("主体对照",len(records),rec["p25-subject"],rec["p26-subject"])
    # 只用开发题已知商品构造指代，不提供客户画像或标准答案给理解模型。
    item=next(iter(targets([tests["D03"]])))
    fact="我在用"+item
    probes=[("我之前那台平板怎么截屏？",[(fact,True)],"exact"),
            ("我之前那台平板怎么截屏？",[(fact,False)],"ask"),
            ("我之前那台平板怎么截屏？",[(fact,True),("我之前买了另一台平板",False)],"ask"),
            ("我家那台打印机怎么配网？",[(fact,True)],"ask"),
            ("平板怎么截屏？",[],"ask")]
    checks=[]
    with use_query_profile("p26-subject"):
        for q,owned,expect in probes:
            r=await process_dialogue_turn(q,[],{},uuid4().hex,owned=owned)
            actual="ask" if r.get("intent_status")=="needs_clarification" else "exact" if r["item_names"]==[item] else "other"
            checks.append(dict(expected=expect,actual=actual,clean=fact not in r.get("rewritten_query","")))
            log("设备指代对照",len(checks),expect,actual)
    cat.check()
    save(path,dict(temperature=config.temperature,dev=records,ownership=checks))


if __name__=="__main__":
    os.environ["CUDA_VISIBLE_DEVICES"]=""
    execute(lambda:asyncio.run(main()))
