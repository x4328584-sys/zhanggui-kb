"""真实 FastAPI 历史接口与隔离集合。无远程调用。"""
import os
from hashlib import sha256
import json
from unittest import TestCase, main
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import mongomock
from fastapi.testclient import TestClient

from app.customer_memory.queue import identity
from app.customer_memory.store import Store
from kb.history import MongoHistoryStore
from kb.web.file_import_service import create_app


class OrdinaryHistory(TestCase):
    def setUp(self):
        self.sid=str(uuid4())
        self.a=identity("customer","test/alice")
        self.b=identity("customer","test/bob")
        self.env={sha256(who.encode()).hexdigest():"test/"+who for who in ("alice","bob")}
        self.history=MongoHistoryStore("mongodb://127.0.0.1")
        self.history._collection=mongomock.MongoClient().db.chat
        self.enterContext(patch("app.customer_memory.worker.Worker.run",new_callable=AsyncMock))
        self.enterContext(patch.dict(os.environ,ZG_MEMORY_ENABLED="1",ZG_MEMORY_USERS=json.dumps(self.env),
                                     ZG_P32_PREVIEW="0",RAG_QUERY_PROFILE="p32-combined"))
        self.app=create_app(query_history_store=self.history,query_execution_mode="live")
        self.client=self.enterContext(TestClient(self.app,base_url="http://127.0.0.1",client=("127.0.0.1",8000)))
        self.store=self.app.state.query_service.memory.store
        self.assertTrue(self.store.authorize_session(self.a,self.sid,create=True))
        self.rows=[self.store.build(self.a,"usage_env","办公室有20人","s1"),
                   self.store.build(self.a,"buying_pref","需要双面打印","s2")]
        for row in self.rows:self.store.insert(row)
        self.store.history.insert_many([
            dict(session_id=self.sid,role="user",query_id="q",text="选哪款",ts=1000),
            dict(session_id=self.sid,role="assistant",query_id="q",text="使用条件 [M2]，人数 [M1]。",
                 memory_scope=self.a,memory_refs=[r["_id"] for r in self.rows],ts=1001)])

    def read(self,who="alice"):
        return self.client.get("/history/"+self.sid,headers={"Authorization":"Bearer "+who})

    def refs(self):
        response=self.read()
        self.assertEqual(response.status_code,200)
        data=response.json()
        self.assertEqual(data["items"],data["history"])
        self.assertNotIn("memory_refs",data["items"][0])
        self.assertNotIn(self.a,response.text)
        self.assertNotIn(self.rows[0]["_id"],response.text)
        return data["items"][1]["memory_refs"]

    def test_active_slot_order_and_flags(self):
        self.store.history.update_one({"role":"assistant"},{"$set":{"text":"只引用 [M2]"}})
        self.assertEqual(self.refs(),[
            dict(marker="M1",category="usage_env",text="办公室有20人",cited=False),
            dict(marker="M2",category="buying_pref",text="需要双面打印",cited=True)])

    def check_redacted(self):
        refs=self.refs()
        self.assertEqual(refs[0],dict(marker="M1",category="",text="该条记忆已失效",cited=True))
        self.assertEqual(refs[1]["text"],"需要双面打印")
        self.assertNotIn("办公室",str(refs))

    def test_replaced_is_not_rewritten_with_new_fact(self):
        self.store.edit(self.a,self.rows[0]["_id"],"办公室有30人")
        self.check_redacted()

    def test_forgotten_preserves_other_reference(self):
        self.store.retire(self.a,self.rows[0]["_id"])
        self.check_redacted()

    def test_wrong_identity_never_reaches_reference_lookup(self):
        with patch.object(self.store,"history_references",side_effect=AssertionError("wrong owner")) as read:
            self.assertEqual(self.read("bob").status_code,404)
            self.assertEqual(self.read("other").status_code,401)
            read.assert_not_called()
        # 即使归档错误地指向别人有效的 document_id，也只显示失效占位。
        other=self.store.build(self.b,"usage_env","办公室有50人","s3")
        self.store.insert(other)
        self.store.history.update_one({"role":"assistant"},{"$set":{"memory_refs":[other["_id"],self.rows[1]["_id"]]}})
        self.check_redacted()

    def test_expired_also_hidden(self):
        self.store.records.update_one({"_id":self.rows[0]["_id"]},{"$set":{"expires":0}})
        self.check_redacted()

    def test_database_failure_is_not_empty_success(self):
        with patch.object(self.store,"history_references",side_effect=OSError("private")):
            result=self.read()
        self.assertEqual(result.status_code,503)
        self.assertNotIn("private",result.text)


class NoMemory(TestCase):
    def test_disabled_keeps_public_shape(self):
        h=MongoHistoryStore("mongodb://127.0.0.1")
        h._collection=mongomock.MongoClient().db.chat
        sid=str(uuid4())
        h._collection.insert_one(dict(session_id=sid,role="assistant",query_id="q",text="原文 [M1]",
                                      memory_scope="internal",memory_refs=["doc"],ts=1000))
        with patch.dict(os.environ,ZG_MEMORY_ENABLED="0"), patch.object(Store,"history_references",
                side_effect=AssertionError("disabled")),TestClient(create_app(query_history_store=h,
                query_execution_mode="live"),base_url="http://127.0.0.1",client=("127.0.0.1",8000)) as client:
            res=client.get("/history/"+sid)
            self.assertEqual(res.status_code,200)
            self.assertNotIn("memory_refs",res.text)
            self.assertNotIn("internal",res.text)
            self.assertEqual(res.json()["history"][0]["text"],"原文 [M1]")


if __name__=="__main__":
    main()
