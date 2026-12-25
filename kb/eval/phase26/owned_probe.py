"""复测开发样例设备指代，仅在隔离的随机 Bank 使用合成客户原话。"""
import asyncio
import argparse
from datetime import datetime
import secrets
import time
from types import SimpleNamespace

from app.customer_memory.engine import Engine
from app.customer_memory.facts import valid
from app.query_process.dialogue.subjects import choose
from app.query_process.dialogue.understanding import understand_turn
from app.query_process.agent.nodes.node_search_embedding import load_search_settings
from kb.eval.phase25.common import (LAB,DATA,execute,fingerprint,get,log,require,save,snapshot,VersionRegistry)


async def via_customer_turn(query,record,engine,target):
    """真实客户流程读合成的单条账本，不写线上历史或客户集合。"""
    from app.customer_memory.turn import handle
    from app.query_process.dialogue.engine import process_dialogue_turn
    from app.query_process.tuning import use_query_profile
    def active(scope,ids=None,limit=100):
        require(scope==record["scope"],"错误的测试账本")
        return [record][:limit] if ids is None or record["_id"] in ids else []
    state=dict(original_query=query,task_id=secrets.token_hex(16),memory_scope=record["scope"])
    mem=SimpleNamespace(engine=engine,store=SimpleNamespace(active=active))
    with use_query_profile("p26-subject"):
        updates=await handle(state,mem,process_dialogue_turn)
    return dict(status=updates["intent_status"],confirmed=updates["item_names"]==[target],
                recalled=any(f["id"]==record["_id"] for f in updates["memory_context"]),
                wrong_auto=bool(updates["item_names"] and updates["item_names"]!=[target]),
                clean=record["fact_text"] not in updates["rewritten_query"])


async def main(live=False,short=False):
    reg=VersionRegistry(load_search_settings())
    catalog=snapshot(reg)
    require(fingerprint(catalog)==get(DATA/"retrieval_baseline.json")["versions_sha256"],"目录版本变化")
    target="华为显示器 B3-241H"
    query="我家那台显示器怎么安装底座？"
    started=datetime.now()
    path=LAB.parent/("phase26_owned_"+started.strftime("%Y%m%d_%H%M%S_%f"))/"probe.json"
    understood=await understand_turn(query,[],{})
    labels=[("control","我在用"),("just_bought","我刚买了"),("now_using","我现在在用"),("using_is","我在用的是")]
    out=dict(scope="recall_and_turn" if live else "recall_and_choose",short=short,
             intent=understood["intent"],rows=[])
    engine=Engine()
    try:
        for label,prefix in labels:
            scope=secrets.token_hex(32)
            doc=secrets.token_hex(32)
            fact=prefix+(" B3-241H" if short else target)
            require(valid(fact,"owned_item"),"原句不符合设备记忆约束")
            row=dict(code=label,deleted=False)
            out["rows"].append(row)
            try:
                record=dict(scope=scope,_id=doc,fact_text=fact,category="owned_item",created=time.time())
                await engine.retain(record)
                recovered=doc in await engine.recall(scope,query)
                kind,names=choose(query,understood["item_names"],catalog,[(fact,recovered)]) or ("delegate",[])
                row.update(recalled=recovered,branch=kind,correct_auto=kind=="owned" and names==[target])
                if live:
                    row["turn"]=await via_customer_turn(query,record,engine,target)
            finally:
                deletion=await engine.client.delete(engine.bank(scope))
                require(deletion.status_code in (200,204,404),"测试库删除失败")
                row["deleted"]=True
                save(path,out)
            log("设备复测",len(out["rows"]),label,row["recalled"],row["branch"],
                row.get("turn",{}).get("status"))
    finally:
        await engine.client.aclose()
    require(snapshot(reg)==catalog,"目录版本变化")
    out["seconds"]=round((datetime.now()-started).total_seconds(),3)
    save(path,out)
    log("设备复测完成",out["seconds"],path)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--short",action="store_true",help="只在客户记忆中写入型号简写")
    args=parser.parse_args()
    execute(lambda:asyncio.run(main(args.live,args.short)))
