"""隔离测试。mongomock 代替远端 Mongo，外部模型由断言替身代替。"""
import asyncio
import hashlib
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import mongomock
from fastapi.testclient import TestClient

from app.customer_memory.facts import candidates, valid
from app.customer_memory.store import Store
from app.customer_memory.turn import handle, upgrade
from app.customer_memory.worker import Worker
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.query_planning import needs_query_plan, validate_query_plan
from kb.history import MongoHistoryStore
from kb.web.file_import_service import create_app

A, B = "a"*64, "b"*64


async def checks():
    assert not candidates("地址是xx路10号，电话13800000000，订单id123，我记得这款支持自清洁，今天促销价2999")
    assert valid("我家客厅45平米","usage_env")
    assert candidates("我家有猫，客户手机号13800000000，推荐什么空调？")==["我家有猫"]
    store = Store(mongomock.MongoClient().db.history)
    engine = SimpleNamespace(recall=AsyncMock(return_value=[]))
    memory = SimpleNamespace(store=store, worker=Worker(store,engine), engine=engine)
    async def turn(text, state=None):
        return await handle({"original_question":text, "task_id":str(uuid4()), "memory_scope":A,
                           "dialogue_state":state or {}}, memory, process_dialogue_turn)
    for scope, text in [(A,"我家客厅45平米"),(A,"我家主卧15平米"),(B,"我家主卧18平米")]:
        store.insert(store.build(scope,"usage_env",text,"same"))
    question = await turn("忘记平米")
    assert len(question["dialogue_state"]["pending"]["ids"])==2
    assert (await turn("第9条",question["dialogue_state"]))["intent_status"]=="needs_clarification"
    assert "已取消" in (await turn("算了",question["dialogue_state"]))["answer"]
    assert (await turn("你好",question["dialogue_state"]))["dialogue_state"]["pending"] is None
    selected = store.records.find_one({"_id":question["dialogue_state"]["pending"]["ids"][1]})
    removed, kept = ("45","15") if "45" in selected["fact_text"] else ("15","45")
    assert "已停用" in (await turn("第 2 条",question["dialogue_state"]))["answer"]
    assert len(store.active(A)) == len(store.active(B)) == 1
    assert "变更" in (await turn("第二条",question["dialogue_state"]))["answer"]
    rebuilt,_=store.model_history(A,[{"query_id":"same","role":"user","text":"客厅45平米，主卧15平米"},
         {"query_id":"same","role":"assistant","text":"你家客厅45平米"}],{})
    assert removed not in str(rebuilt) and kept in str(rebuilt)
    assert len(rebuilt)==1 and rebuilt[0]["role"]=="user"
    row=store.active(A)[0]
    async def delayed(r):
        store.retire(A,r["_id"])
        store.dispatch()
        store.tasks.update_many({},{"$set":{"status":"done"}})
    engine.retain=delayed
    await memory.worker.process({"operation":"retain","scope":A,"target":row["_id"]})
    store.dispatch()
    assert store.tasks.count_documents({"operation":"delete","status":"pending"})==1
    store.insert(store.build(A, "owned_item", "我买过A100空调", "q1"))
    legacy={"version":1,"last_task_id":"","revision":1,"last_intent":"product_query","confirmed_entities":[],
            "pending":{"question":"之前那台空调怎么清洗","item_names":["空调"],"candidates":[
             {"entity_id":"1","name":"A100","source":"milvus","query_name":"空调"},
             {"entity_id":"2","name":"A200","source":"milvus","query_name":"空调"}],
            "confirmed_entities":[],"requested_slot":"item_names","clarification_round":1}}
    assert upgrade(legacy)["pending"]["pending_type"]=="product"
    product=await turn("第2款",legacy)
    assert product["item_names"]==["A200"] and not product["memory_extract"]
    assert "清洗" in engine.recall.await_args.args[1]
    base={"memory_comparison":True,"original_query":"换一台合适的空调跟 A100 比较","item_names":["A100"],"intent_status":"clear"}
    assert needs_query_plan(base)
    plan={"mode":"parallel","subqueries":[{"id":"q1","query":"推荐适合客厅的空调","item_names":[],
         "depends_on":[],"use_hyde":False,"use_web":False},{"id":"q2","query":"A100功耗","item_names":["A100"],
         "depends_on":[],"use_hyde":False,"use_web":False}]}
    assert validate_query_plan(plan,base)["subqueries"][0]["item_names"]==[]
    try:
        validate_query_plan(plan,{**base,"memory_comparison":False})
        raise AssertionError("不能放宽普通查询")
    except ValueError:
        pass
    print("PASS privacy, confirmation, stale selection, invalidation, retain race, SKU recovery and planning")


def api():
    store = MongoHistoryStore("mongodb://127.0.0.1")
    store._collection=mongomock.MongoClient().db.history
    tokens = {hashlib.sha256(key.encode()).hexdigest():"shop/"+key for key in [A,B]}
    with patch.dict(os.environ, ZG_MEMORY_ENABLED="1", ZG_MEMORY_USERS=json.dumps(tokens)), \
         patch("app.customer_memory.worker.extract",AsyncMock(return_value=[("usage_env","我家客厅45平米")])), \
         patch("app.customer_memory.engine.Engine.retain",AsyncMock()), \
         patch("app.customer_memory.engine.Engine.delete",AsyncMock()), \
         patch("app.customer_memory.engine.Engine.recall",AsyncMock(return_value=[])):
        app=create_app(query_history_store=store)
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1",2012)) as c:
            with patch.dict(os.environ, ZG_P26_PREVIEW="1"):
                assert c.get("/p26.html").status_code==404
            assert c.get("/memories").status_code==401
            c.headers["Authorization"]="Bearer "+A
            def post(text):
                r=c.post("/query",json={"query":text, "session_id":"s1","is_stream":False})
                assert r.status_code==200, (r.status_code,r.json().get("error_code"))
                return r.json()
            post("我家客厅45平米")
            for _ in range(50):
                data=c.get("/memories").json()
                if data["items"]:
                    break
                time.sleep(.1)
            doc=data["items"][0]["document_id"]
            assert "45" in c.get("/memories/"+doc+"/source").json()["text"]
            c.headers["Authorization"]="Bearer "+B
            assert not c.get("/memories").json()["items"]
            assert c.get("/history/s1").status_code==404
            assert c.get("/stream/s1").status_code==404
            assert c.delete("/memories/"+doc).status_code==409
            c.headers["Authorization"]="Bearer "+A
            assert "已更正" in post("客厅改为50平米")["answer"]
            doc=c.get("/memories").json()["items"][0]["document_id"]
            assert c.patch("/memories/"+doc, json={"fact_text":"客厅55平米"}).status_code==200
            assert "已停用" in post("忘记客厅")["answer"]
            assert "45平米" in c.get("/history/s1").text
            assert not c.get("/memories").json()["items"]
    print("PASS HTTP + LangGraph + background worker, isolation, source, edit and forget")


def preview():
    from app.query_process.tuning import current_query_tuning, PROFILES
    store = MongoHistoryStore("mongodb://127.0.0.1")
    store._collection = mongomock.MongoClient().db.history
    async def run(state, emit, *, stream):
        assert state.get("memory_scope")
        p = current_query_tuning()
        name = ("preview" if p is PROFILES["p26-subject"] else "p27" if p is PROFILES["p27-manual"]
                else "default" if p is None else "unknown")
        return dict(status="completed", answer=name)
    with patch.dict(os.environ, ZG_MEMORY_ENABLED="1", ZG_MEMORY_LOCAL_OWNER="1",
                    ZG_P26_PREVIEW="1", ZG_P27_PREVIEW="1", ZG_MEMORY_USERS="{}", RAG_QUERY_PROFILE="baseline"):
        app = create_app(query_history_store=store, query_runner=run, query_execution_mode="live")
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 2012)) as c:
            assert c.get("/p26.html").status_code == 200
            assert c.get("/p27.html").status_code == 200
            assert c.get("/p27.html",headers={"Sec-Fetch-Site":"cross-site"}).status_code == 403
            with patch.dict(os.environ, ZG_P27_PREVIEW="0"):
                assert c.get("/p27.html").status_code == 404
                assert c.post("/query",json={"session_id":"p27_"+str(uuid4()),"query":"检查会话"}).status_code==404
                assert c.get("/p26.html").status_code == 200
            assert c.post("/query",json={"session_id":"p27_bad","query":"检查会话"}).status_code==404
            assert c.get("/p26.html", headers={"Sec-Fetch-Site":"cross-site"}).status_code == 403
            with patch.dict(os.environ, ZG_P26_PREVIEW="0"):
                assert c.get("/p26.html").status_code == 404
            for prefix, expected in [("p26_", "preview"), ("p27_", "p27"), ("", "default")]:
                sid = prefix + str(uuid4())
                r = c.post("/query", json={"session_id":sid, "query":"检查会话"})
                assert r.status_code == 200 and r.json()["answer"] == expected
                assert expected in c.get("/history/" + sid).text
    print("PASS local preview access, disabled and token modes, persisted routing")


if __name__=="__main__":
    asyncio.run(checks())
    api()
    preview()
