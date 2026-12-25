"""用隔离内存集合核验 P32 本机灰度，禁止连接模型和外部数据库。"""
import os
from contextlib import ExitStack
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import mongomock
from fastapi.testclient import TestClient
from app.customer_memory.api import preview_owner
from app.customer_memory.facts import valid
from app.customer_memory.queue import identity
from app.query_process.tuning import PROFILES, current_query_tuning
from kb.history import MongoHistoryStore
from kb.web.file_import_service import create_app


class TestPreview(TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.dict(os.environ, ZG_MEMORY_ENABLED="1", ZG_MEMORY_USERS="{}",
             ZG_MEMORY_LOCAL_OWNER="1", ZG_P32_PREVIEW="1", ZG_P32_TRIAL_RUN="", RAG_QUERY_PROFILE="p26-subject"))
        history = MongoHistoryStore("mongodb://127.0.0.1")
        history._collection = mongomock.MongoClient().db.chat
        self.sid = "p32_"+str(uuid4())
        self.owner, self.trial = identity("local", "owner"), preview_owner()
        self.seen = []
        async def run(state, emit, *, stream):
            self.seen.append((state["memory_scope"], current_query_tuning(), state["chat_history"]))
            return {"answer":"回复", "status":"completed"}
        stack.enter_context(patch("app.customer_memory.worker.Worker.run", new_callable=AsyncMock))
        self.app = create_app(query_history_store=history, query_runner=run, query_execution_mode="live")
        self.c = stack.enter_context(TestClient(self.app, base_url="http://127.0.0.1",client=("127.0.0.1",2012)))
        self.memory = self.app.state.query_service.memory
        self.store = self.memory.store

    def post(self, sid):
        return self.c.post("/query", json={"session_id":sid,"query":"推荐"})

    def test_access(self):
        self.assertEqual(self.c.get("/p32.html").status_code,200)
        for path in ["/p32.html", "/p32/memories", "/history/"+self.sid, "/stream/"+self.sid]:
            self.assertEqual(self.c.get(path,headers={"Origin":"http://other.test"}).status_code,403)
        for s in ["p32_bad",self.sid.upper(),self.sid.replace("-", "")]:
            self.assertEqual(self.post(s).status_code,404)
        with patch.dict(os.environ,ZG_P32_PREVIEW="0"):
            self.assertEqual(self.post(self.sid).status_code,404)
            for path in ["/p32.html","/p32/memories","/history/"+self.sid,"/stream/"+self.sid]:
                self.assertEqual(self.c.get(path).status_code,404)
            self.assertEqual(self.c.delete("/history/"+self.sid).status_code,404)
        with patch.object(self.memory, "local", False):
            self.assertEqual(self.c.get("/p32.html").status_code,404)
            self.assertIn(self.post(self.sid).status_code,[401,404])
        self.assertEqual(self.store.sessions.count_documents({}),0)
        self.assertEqual(self.c.get("/query.html").status_code,200)

    def test_profile_covers_both_phases(self):
        seen = []
        def observe(*args):
            seen.append(current_query_tuning())
            return [], {}
        with patch.object(self.store, "model_history", side_effect=observe):
            for sid in [self.sid, str(uuid4()), self.sid]:
                self.assertEqual(self.post(sid).status_code,200)
        self.assertEqual(seen,[PROFILES[k] for k in ("p32-combined","p26-subject","p32-combined")])
        self.assertEqual([(s,p) for s,p,h in self.seen], list(zip((self.trial,self.owner,self.trial),seen)))

    def test_memory_routes(self):
        self.assertNotEqual(preview_owner(uuid4().hex), self.trial)
        self.assertNotEqual(self.trial, self.owner)
        self.assertRaises(ValueError,preview_owner,"local")
        old = self.store.build(self.owner,"usage_env","办公室有60人","a")
        new = self.store.build(self.trial,"usage_env","办公室有20人","b")
        for r in (old,new):
            self.store.insert(r)
        for prefix, mine, other in [("",old,new), ("/p32",new,old)]:
            path=prefix+"/memories"
            self.assertEqual([v["document_id"] for v in self.c.get(path).json()["items"]],[mine["_id"]])
            self.assertEqual(self.c.get(path+"/"+other["_id"]+"/source").status_code,404)
            self.assertEqual(self.c.delete(path+"/"+other["_id"]).status_code,409)
            self.assertEqual(self.c.patch(path+"/"+other["_id"],json={"fact_text":"办公室有10人"}).status_code,409)
        self.assertEqual(self.c.patch("/p32/memories/"+new["_id"],
                                       json={"fact_text":"每个月打印3000页"}).status_code,200)
        self.assertEqual(self.store.active(self.owner)[0]["fact_text"],"办公室有60人")

    def test_history_order_and_invalidation(self):
        self.store.authorize_session(self.trial,self.sid,create=True)
        rows = [self.store.build(self.trial,"usage_env","办公室有20人","a"),
                self.store.build(self.trial,"buying_pref","需要双面打印","b")]
        for row in rows:
            self.store.insert(row)
        self.store.history.insert_one(dict(session_id=self.sid,role="assistant", query_id="c",text="条件 [M2]",
                                memory_scope=self.trial,memory_refs=[r["_id"] for r in rows],ts=10000))
        def read():
            return self.c.get("/history/"+self.sid).json()["items"][0]["memory_refs"]
        self.assertEqual([(x["marker"],x["cited"]) for x in read()],[("M1",False),("M2",True)])
        self.store.retire(self.trial,rows[0]["_id"])
        self.assertNotIn("20人",str(read()))
        self.assertEqual(read()[1]["text"],rows[1]["fact_text"])
        self.assertNotIn(rows[0]["_id"],str(read()))

    def test_no_legacy_claim(self):
        self.store.history.insert_one({"session_id":self.sid,"role":"user","text":"已有会话"})
        self.assertEqual(self.post(self.sid).status_code,404)
        self.assertEqual(self.c.delete("/history/"+self.sid).status_code,404)

    def test_worker_profile(self):
        import asyncio
        observed = []
        async def fake(text):
            observed.append(valid(text,"usage_env"))
            return [("usage_env",text)] if observed[-1] else []
        async def check():
            for s, scope in [(self.sid,self.trial),("ordinary",self.owner)]:
                job = dict(scope=scope,operation="extract",target="x")
                user = dict(session_id=s,text="每个月打印3000页", ts=200000)
                with patch.object(self.store,"source",return_value=user), patch.dict(os.environ,ZG_P32_PREVIEW="0"):
                    await self.memory.worker.process(job)
                self.assertIs(current_query_tuning(),PROFILES["p26-subject"])
        with patch("app.customer_memory.worker.extract",fake):
            asyncio.run(check())
        self.assertEqual(observed,[True,False])
        self.assertEqual(len(self.store.active(self.trial)),1)
        self.assertEqual(len(self.store.active(self.owner)),0)

    def test_natural_lookup(self):
        from app.customer_memory.lookup import select
        from app.query_process.tuning import use_query_profile
        people, volume, week = [{"text":text,"category":"usage_env"}
                                for text in ("办公室有20个人","每个月打印3000页","每周打印600页")]
        rows = [people, volume, week]
        with use_query_profile("p32-combined"):
            for q in ("我办公室多少人？","我办公室有多少个人？","你还记得我们办公室有几个人吗？"):
                self.assertEqual(select(q,rows),[people])
            self.assertEqual(select("我每个月打印多少页？",rows),[volume])
            self.assertEqual(select("我每周打印多少页？",rows),[week])
            self.assertIsNone(select("这款打印机能供多少个人用？",rows))
        self.assertEqual(select("我办公室多少人？",rows),[])


class TestManualScope(IsolatedAsyncioTestCase):
    def test_intent(self):
        from kb.query_process.node_item_name_confirm import manual_scope
        for query in ("手册里有没有写最长寿命？", "从说明书看最大电流是多少？",
                      "如何联网？", "打印机联网失败怎么办？", "联网后有几个指示灯？",
                      "只按手册回答，不要参考网上资料", "不要联网查"):
            self.assertTrue(manual_scope(query), query)
        for query in ("请联网查一下说明书", "首次联网后闪灯，请上网核实一下", "哪里找说明书？",
                      "对比手册和官网", "手册下载地址", "怎么重启？", "两台设备的区别？"):
            self.assertFalse(manual_scope(query),query)
        pending = {"question":"手册里怎么说？","candidates":[{"name":"甲"},{"name":"乙"}]}
        self.assertEqual(manual_scope("第二款",pending),"manual")
        self.assertFalse(manual_scope("换个问题，怎么重启？",pending))

    async def test_branch_and_subqueries(self):
        from types import SimpleNamespace
        from app.query_process.query_execution import build_subquery_state
        from app.query_process.tuning import use_query_profile
        from kb.query_process.node_item_name_confirm import node_item_name_confirm
        node = "kb.query_process.node_item_name_confirm.process_dialogue_turn"
        for profile, query, permitted, expected in (
                ("p26-subject","说明书写了什么",True,True),
                ("p31-scope","设备首次联网后怎么检查？",True,True),
                ("p32-combined","设备首次联网后怎么检查？",True,False),
                ("p32-combined","两款设备手册中各自怎么描述？",True,False),
                ("p32-combined","联网查一下说明书",True,True),
                ("p32-combined","联网查一下说明书",False,False)):
            ctx=SimpleNamespace(context=SimpleNamespace(history_store=None,allow_web_search=permitted))
            plan={"enabled_directions":["question_vector","hyde_vector","web_search"],"branch_top_k":8}
            reply=dict(intent_status="clear", item_names=["甲"], retrieval_plan=plan)
            with use_query_profile(profile),patch(node,new=AsyncMock(return_value=reply)):
                data=await node_item_name_confirm({"original_question":query},ctx)
                sub=build_subquery_state(data,dict(id="q1",use_hyde=True,use_web=True,item_names=["甲"]),"改写")
            for row in [data,sub]:
                p=row["retrieval_plan"]
                self.assertEqual(p["branch_top_k"],8)
                self.assertEqual("web_search" in p["enabled_directions"],expected)
                self.assertIn("hyde_vector",p["enabled_directions"])
            self.assertIn("web_search",plan["enabled_directions"])


if __name__ == "__main__":
    main()
