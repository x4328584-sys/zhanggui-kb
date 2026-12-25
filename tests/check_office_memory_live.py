"""隔离的真实接口验收。使用本机测试 MongoDB、随机 Bank、项目 Qwen 和生效手册。"""
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from pymongo import MongoClient

from app.customer_memory.engine import Engine
from app.customer_memory.queue import identity
from app.query_process.agent.nodes.node_search_embedding import search_observer
from kb.history import MongoHistoryStore
from kb.web.file_import_service import create_app
from kb.web.query_runner import run_query_graph

DB_URI = "mongodb://127.0.0.1:27189"
OUT = Path("outputs/customer_memory_20261215")
MODEL = "华为显示器 B3-241H"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    customer = "qa/" + uuid4().hex
    scope = identity("customer", customer)
    bank = Engine.bank(scope)
    uri = "http://127.0.0.1:8888/v1/default/banks/" + bank
    name = "zg_test_" + uuid4().hex
    client = MongoClient(DB_URI, serverSelectionTimeoutMS=3000)
    client.admin.command("ping")
    store = MongoHistoryStore(DB_URI, name, "history")
    db = client[name]
    mapping = {hashlib.sha256(token.encode()).hexdigest():customer}
    report = {"run":datetime.now().astimezone().isoformat(timespec="seconds"),
              "services":["MongoDB loopback test", "Qwen", "Hindsight", "Milvus active", "p26-subject"],
              "checks":{}, "retrieval":{}, "actual_recall":{}}
    branches = []
    def check(key, flag):
        report["checks"][key] = bool(flag)
        print("PASS" if flag else "FAIL",key,flush=True)
    async def runner(state, emit, *, stream):
        def observe(direction, names, text):
            branches.append((direction, set(names), text))
        handle = search_observer.set(observe)
        try:
            return await run_query_graph(state,emit,stream=stream,history_store=store)
        finally:
            search_observer.reset(handle)

    with httpx.Client(trust_env=False, timeout=30) as remote:
        def absent_bank():
            response = remote.get(uri.rsplit("/",1)[0],params={"limit":100,"offset":0})
            response.raise_for_status()
            page = response.json()
            return page["total"]==len(page["banks"]) and not any(b["bank_id"]==bank for b in page["banks"])
        assert absent_bank()
        try:
            with patch.dict(os.environ,ZG_MEMORY_ENABLED="1", ZG_MEMORY_USERS=json.dumps(mapping),
                            RAG_QUERY_PROFILE="p26-subject"), TestClient(
                    create_app(query_history_store=store,query_runner=runner,query_execution_mode="live"),
                    base_url="http://127.0.0.1",client=("127.0.0.1",1201),
                    headers={"Authorization":"Bearer "+token}) as c:
                def ask(sid,text):
                    branches.clear()
                    r = c.post("/query", json={"session_id":sid,"query":text,"is_stream":False})
                    assert r.status_code == 200,r.status_code
                    result = r.json()
                    assert result["status"] in ("completed","needs_clarification"),result["status"]
                    return result
                def wait():
                    for i in range(300):
                        data = c.get("/memories?size=50").json()
                        if not any(data[k] for k in ("waiting","running","pending")):
                            assert not data["failed"]
                            return {row["fact_text"]:row["document_id"] for row in data["items"]}
                        if i and i%40==0:
                            print("waiting",data["running"],data["pending"],flush=True)
                        time.sleep(.5)
                    raise RuntimeError("queue timeout")
                def recall(label,query,target):
                    ids = c.portal.call(store.memory.engine.recall,scope,query)
                    report["actual_recall"][label] = len(ids)
                    check(label,target is not None and target in ids)
                def retrieved(key, result, wanted):
                    refs = result.get("memory_refs",[])
                    cites = result.get("citations",[])
                    trace = report["retrieval"][key] = dict(
                        branches=len(branches),references=len(cites),scope_ok=bool(branches) and
                        all(names=={wanted} for _,names,_ in branches),
                        raw_in_query=any(r["text"] in query for r in refs for _,_,query in branches),
                        user_cited=any(r["category"]=="owned_item" and r["cited"] for r in refs),
                        manual_cited=bool(re.search(r"\[\d+\]", result["answer"])),
                        all_citations_ok=bool(cites) and all(wanted.split()[-1] in r.get("file_title","") for r in cites))
                    check(key,trace["scope_ok"] and not trace["raw_in_query"] and trace["manual_cited"]
                          and trace["all_citations_ok"] and trace["user_cited"])
                def absent(doc):
                    return bool(doc and remote.get(uri+"/documents/"+doc).status_code==404)
                office = "我们办公室有20人"
                volume = "我们每月打印3000页"
                preference = "我想要支持双面打印的打印机"
                wireless = "需要带无线功能的打印机"
                battery = "我偏好大容量电池的笔记本"
                budget = "打印机预算3000元"
                other = "电脑预算7000元"
                device = "我现在在用"+MODEL
                issue = "我的打印机频繁卡纸还没解决"
                ask("first","，".join([office,volume,preference,wireless,battery,
                     "我记得这款支持自清洁","电话13800000000","订单号123456789","今天促销价1999元"]))
                ask("second","，".join([budget,other,device,issue]))
                data = wait()
                report["counts"] = dict(Counter(r["category"] for r in db.memory_records.find({"status":"active"})))
                report["matched"] = [x in data for x in (office,volume,preference,wireless,battery,budget,other,device,issue)]
                check("all_four_categories",set(report["counts"])=={"owned_item","usage_env","buying_pref","service_note"})
                check("office_demands",all(report["matched"]) and len(data)==9)
                check("claim_privacy_price_excluded",not any(re.search("自清洁|促销|138000|订单",x) for x in data))
                check("source",bool(data.get(preference)) and
                      preference in c.get("/memories/"+data[preference]+"/source").json()["text"])
                recall("recall_device","我家那台显示器怎么安装底座？",data.get(device))
                recall("recall_preference","打印机双面打印需求",data.get(preference))
                recall("recall_budget","打印机预算",data.get(budget))
                info = ask("third","我们办公室有多少人？")
                check("office_lookup","20" in info["answer"] and "[M" in info["answer"] and not info["citations"])
                check("volume_lookup","3000页" in ask("third","我们每月打印多少页？")["answer"])
                check("preference_lookup","双面打印" in ask("third","我对打印机有什么要求？")["answer"])
                check("service_lookup","卡纸" in ask("third","我的打印机有什么未解决的故障？")["answer"])
                check("budget_lookup","3000" in ask("third","我的打印机预算是多少？")["answer"])
                check("history_first","办公室" in ask("third","第一次问了什么")["answer"] and not branches)
                check("history_empty","没有" in ask("blank","上一句说了什么？")["answer"])
                check("budget_changed","已更正" in ask("fourth","打印机预算改为5000元")["answer"])
                updated = wait()
                new = next((d for k,d in updated.items() if "5000" in k),None)
                check("retired_remote_deleted",absent(data.get(budget)) and bool(new)
                      and budget not in updated and other in updated)
                recall("recall_updated_budget","打印机预算",new)
                response = ask("third","打印机预算是多少？")
                check("new_budget_only","5000" in response["answer"] and "3000" not in response["answer"])
                answer = ask("fourth","这台显示器的建议零售价是多少？")
                check("no_price_claim","无法" in answer["answer"] and not re.search(r"\d",answer["answer"]) and not branches)
                answer = ask("monitor","我家那台显示器怎么安装底座？")
                retrieved("device_manual",answer,MODEL)
                check("history_products",MODEL in ask("monitor","我们聊过哪些商品？")["answer"])
                missing = ask("unsupported",MODEL+" 内置电池容量是多少毫安时？")
                check("manual_missing_not_invented",bool(branches) and all(names=={MODEL} for _,names,_ in branches)
                      and re.search("未说明|未提及|没有提供|未提供|无法|没有说明|未给出|未明确|未列",missing["answer"])
                      and not re.search(r"\d+\s*(?:mAh|毫安|元)|不支持|没有内置电池",missing["answer"],re.I))
                other_screen = "华为显示器 B3-271Q"
                pair = ask("pair","我家那台显示器和"+other_screen+"分别怎么安装底座？")
                scopes = [names for _,names,_ in branches]
                pair_refs = [r.get("file_title","") for r in pair["citations"]]
                indices = {int(n) for n in re.findall(r"\[(\d+)\]",pair["answer"])}
                cited = [pair_refs[n-1] for n in indices if 0 < n <= len(pair_refs)]
                report["retrieval"]["pair"] = dict(branches=len(branches),
                    scoped=bool(scopes) and all(len(group)==1 for group in scopes)
                    and set().union(*scopes)=={MODEL,other_screen},
                    memory_cited=any(r["category"]=="owned_item" and r["cited"] for r in pair.get("memory_refs",[])),
                    two_manuals=all(any(n.split()[-1] in f for f in pair_refs) for n in (MODEL,other_screen)),
                    cited_both=all(any(n.split()[-1] in title for title in cited) for n in (MODEL,other_screen)),
                    markers=len(indices), valid_markers=len(cited)==len(indices))
                stats=report["retrieval"]["pair"]
                check("separate_manual_scopes",stats["scoped"] and stats["two_manuals"])
                check("pair_both_referenced",stats["memory_cited"] and stats["cited_both"] and stats["valid_markers"])
                for key,query in [("wrong_brand","我家那台戴尔显示器怎么安装底座？"),
                                  ("returned","我之前那台显示器已经退了，怎么安装底座？")]:
                    result = ask(key,query)
                    check(key,result["status"]=="needs_clarification" and not branches)
                ask("second","我刚买了"+other_screen)
                wait()
                option = ask("ambiguous","我家那台显示器怎么安装底座？")
                check("same_type_ask",option["status"]=="needs_clarification" and not branches)
                check("forget","已停用" in ask("fourth","忘记打印机预算")["answer"])
                final = wait()
                check("forget_only_selected",absent(new) and other in final and preference in final)
                unknown = ask("third","我的打印机预算是多少？")
                check("unknown_after_forget","没有" in unknown["answer"] and not unknown["memory_refs"])
                check("archived","3000元" in c.get("/history/second").text)
                check("no_resurrection","3000元" not in ask("second","我第一次问了什么")["answer"])
                check("cross_session_first","20人" in ask("first","第一次问了什么")["answer"])
                lookup = ask("first","我对打印机有什么要求？")
                check("preference_not_fabricated","双面打印" in lookup["answer"] and
                      "我想要支持" in lookup["answer"] and not lookup["citations"])
                for _ in range(11):
                    ask("third","我的电脑预算是多少？")
                first=ask("third","我第一个问题是什么？")
                check("beyond_recent_window","办公室" in first["answer"] and not first["citations"] and not branches)
                check("out_of_range","没有" in ask("third","我第100次问了什么")["answer"])
                check("no_dead_jobs",db.memory_tasks.count_documents({"status":{"$ne":"done"}})==0)
        finally:
            report["bank_cleaned"] = remote.delete(uri).status_code in (200,204,404) and absent_bank()
            client.drop_database(name)
            report["test_db_cleaned"] = name not in client.list_database_names()
            client.close()
            report["passed"] = sum(report["checks"].values())
            report["total"] = len(report["checks"])
            (OUT/"live.json").write_text(json.dumps(report,ensure_ascii=False,indent=2), encoding="utf8")
            print("finished",report["passed"],report["total"],report["bank_cleaned"],report["test_db_cleaned"])
    assert report["passed"] == report["total"] and report["bank_cleaned"] and report["test_db_cleaned"]


if __name__=="__main__":
    main()
