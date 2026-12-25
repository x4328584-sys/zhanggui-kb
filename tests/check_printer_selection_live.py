"""真实服务参与的隔离查询。只创建、清理本脚本自己的随机测试库和 Bank。"""
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time
from uuid import uuid4
from unittest.mock import patch
import httpx
from fastapi.testclient import TestClient
from pymongo import MongoClient

from app.customer_memory.engine import Engine
from app.customer_memory.queue import identity
from app.recommendation.printers import verified_cards
from kb.history import MongoHistoryStore
from kb.web.file_import_service import create_app

OUT = Path("outputs/printer_trial_20261215")
EXAMPLE = "我们办公室有20人，每月打印3000页，我想要支持双面打印的打印机，打印机预算3000元。"


def main(extra_checks=None, out=OUT):
    out.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    customer = "qa/"+uuid4().hex
    scope = identity("customer",customer)
    dbname = "zg_test_"+uuid4().hex
    uri = "mongodb://127.0.0.1:27189"
    mongo = MongoClient(uri,serverSelectionTimeoutMS=3000)
    mongo.admin.command("ping")
    bank = Engine.bank(scope)
    base = "http://127.0.0.1:8888/v1/default/banks"
    report = {"checked_at":datetime.now().astimezone().isoformat(timespec="seconds"),"checks":{}}
    def check(tag, result):
        report["checks"][tag]=bool(result)
        print("PASS" if result else "FAIL",tag)
    def proof(r):
        ids={int(s) for s in re.findall(r"\[(\d+)\]",r["answer"])}
        return ids and ids==set(range(1,len(r['citations'])+1)) and all(
            a["source_type"]=="milvus" and a["evidence_id"] in valid for a in r['citations'])
    with httpx.Client(trust_env=False,timeout=25) as api:
        def absent():
            data=api.get(base,params={"limit":100}).json()
            return data["total"]==len(data["banks"]) and not any(b["bank_id"]==bank for b in data["banks"])
        assert absent()
        try:
            store=MongoHistoryStore(uri,dbname,"history")
            users={hashlib.sha256(token.encode()).hexdigest():customer}
            with patch.dict(os.environ,ZG_MEMORY_ENABLED="1",ZG_MEMORY_USERS=json.dumps(users),RAG_QUERY_PROFILE="p26-subject"), TestClient(
                    create_app(query_history_store=store),base_url="http://127.0.0.1",client=("127.0.0.1",1400),
                    headers={"Authorization":"Bearer "+token}) as c:
                def ask(sid,text):
                    result=c.post("/query",json={"session_id":sid,"query":text,"is_stream":False})
                    assert result.status_code==200,result.status_code
                    data=result.json()
                    assert data["status"]!="failed"
                    return data
                def wait():
                    for _ in range(240):
                        r=c.get("/memories?size=50").json()
                        if not any(r[k] for k in ("waiting","running","pending")):
                            assert not r["failed"]
                            return r['items']
                        time.sleep(.5)
                    raise TimeoutError()
                cards=verified_cards()
                valid={f"milvus:{s['pk']}":card['name'] for card in cards for s in card["specs"]}
                report.update(verified_cards=len(cards),verified_specs=len(valid))
                check("live_pk_verification",len(cards)==21 and len(valid)==45)
                broad=ask("broad","推荐个打印机")
                check("no_model_demand",not broad["citations"] and "型号" not in broad["answer"] and "双面" in broad["answer"])
                submitted=c.post("/query",json={"session_id":"first","query":EXAMPLE,"is_stream":True})
                assert submitted.status_code==202
                stream=c.get("/stream/first",params={"query_id":submitted.json()["query_id"]})
                events=[]
                for block in stream.text.replace("\r\n","\n").split("\n\n"):
                    frame=dict(line.split(":",1) for line in block.splitlines() if ":" in line)
                    if "event" in frame and "data" in frame:
                        events.append((frame["event"].strip(),json.loads(frame["data"])))
                r=events[-1][1]
                check("stream_final",events[-1][0]=="final" and sum(k=="final" for k,_ in events)==1)
                check("stream_matches_answer","".join(d["text"] for k,d in events if k=="delta")==r["answer"])
                a=r["answer"]
                report["first_models"]=list(dict.fromkeys(valid[x['evidence_id']] for x in r['citations']))
                report["first_source_count"]=len(r["citations"])
                check("implicit_recommendation","LJ2680DN" in a and "CS2610DNW" in a and "后台整理" not in a)
                check("current_requirements",all(k in a for k in ("20 人","3,000 页","3,000 元","双面")))
                check("no_guessed_price","不能确认" in a and "报价" in a and "建议月印量" in a)
                check("real_citations",proof(r) and len(set(report["first_models"]))==2)
                check("no_bogus_memory_reference",not r["memory_refs"] and "[M" not in a)
                check("citation_ownership",all(valid[ref["evidence_id"]] in a for ref in r["citations"]))
                check("still_enqueued",mongo[dbname].history.count_documents({"session_id":"first","memory_outbox.operation":"extract"})==1)
                quick=ask("first","那需要彩打呢？")
                check("immediate_follow_up","CS2610DNW" in quick["answer"] and "LJ2680DN" not in quick["answer"] and "3,000 页" in quick["answer"] and proof(quick))
                rows=wait()
                check("four_facts",len(rows)==4 and {r['category'] for r in rows}=={"usage_env","buying_pref"})
                check("original_retained",EXAMPLE in c.get("/history/first").text)
                check("archive_citations",mongo[dbname].history.find_one({"session_id":"first","role":"assistant","memory_outbox.operation":"extract"})['citations']==r['citations'])
                second=ask("next","按我的需求推荐一下")
                check("cross_session",proof(second) and "LJ2680DN" in second["answer"] and "3,000 页" in second["answer"])
                check("memory_attribution",len(second["memory_refs"])==4 and all(m["cited"] for m in second["memory_refs"]))
                for sid,label in [("next","same_session"),("fresh","new_session")]:
                    result=ask(sid,"所以有什么推荐")
                    check(label+"_followup",result["status"]=="completed" and proof(result)
                          and all(n in result["answer"] for n in report["first_models"])
                          and len(result["memory_refs"])==4 and all(m["cited"] for m in result["memory_refs"]))
                check("no_reextract",mongo[dbname].history.count_documents({"memory_outbox.operation":"extract"})==1)
                response=ask("other","打印机预算改成5000元")
                check("budget_change","已更正" in response["answer"])
                wait()
                third=ask("third","帮我推荐一款打印机")
                check("updated_budget_only","5,000 元" in third["answer"] and "3,000 元" not in third["answer"])
                check("forget","已停用" in ask("other","忘记打印机预算")["answer"])
                wait()
                fourth=ask("fourth","帮我推荐打印机")
                check("forgotten_not_used","5,000 元" not in fourth["answer"] and "3,000 元" not in fourth["answer"] and proof(fourth))
                if extra_checks:
                    extra_checks(ask,wait,check,report)
                    wait()
                check("no_dead_tasks",mongo[dbname].memory_tasks.count_documents({"status":{"$ne":"done"}})==0)
        finally:
            report["bank_cleaned"] = api.delete(base+"/"+bank).status_code in (200,204,404) and absent()
            mongo.drop_database(dbname)
            report["db_cleaned"]=dbname not in mongo.list_database_names()
            mongo.close()
            report.update(passed=sum(report["checks"].values()),total=len(report["checks"]))
            (out/"live.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
            print("finished",report["passed"],report["total"],report["bank_cleaned"],report["db_cleaned"])
    assert report["passed"]==report["total"] and report["bank_cleaned"] and report["db_cleaned"]


if __name__=="__main__":
    main()
