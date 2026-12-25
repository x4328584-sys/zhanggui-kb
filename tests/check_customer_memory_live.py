"""只用合成数据，Mongo 使用测试替身，Qwen 与 Hindsight 使用真实接口。"""
import hashlib
import json
import os
import secrets
import time
from unittest.mock import patch

import httpx
import mongomock
from fastapi.testclient import TestClient

from app.customer_memory.engine import Engine
from app.customer_memory.queue import identity
from kb.history import MongoHistoryStore
from kb.web.file_import_service import create_app


def main():
    token = secrets.token_hex(32)
    name = "qa/" + secrets.token_hex(16)
    scope = identity("customer", name)
    bank = Engine.bank(scope)
    store = MongoHistoryStore("mongodb://127.0.0.1")
    collection = store._collection = mongomock.MongoClient().db.history
    mapping = {hashlib.sha256(token.encode()).hexdigest():name}
    try:
        with patch.dict(os.environ, ZG_MEMORY_ENABLED="1", ZG_MEMORY_USERS=json.dumps(mapping)), TestClient(
            create_app(query_history_store=store), base_url="http://127.0.0.1", client=("127.0.0.1",1201),
            headers={"Authorization":"Bearer "+token}) as c:
            def ask(sid, text):
                reply = c.post("/query", json={"session_id":sid,"query":text,"is_stream":False})
                assert reply.status_code == 200, reply.status_code
                return reply.json()
            def wait():
                for _ in range(150):
                    data = c.get("/memories").json()
                    if not any(data[k] for k in ("waiting","running","pending")):
                        assert not data["failed"]
                        return data
                    time.sleep(.5)
                raise RuntimeError("queue timeout")
            ask("first","我家客厅45平米，我喜欢静音，我记得这款支持自清洁")
            assert wait()["total"]==2
            reply = ask("second","我家客厅多少平米？")
            assert "45" in reply["answer"] and any(r["cited"] for r in reply["memory_refs"])
            assert "已更正" in ask("second","客厅改成50平米")["answer"]
            wait()
            answer = ask("third","我家客厅多少平米？")["answer"]
            assert "50" in answer and "45" not in answer
            assert "已停用" in ask("second","忘记客厅")["answer"]
            remaining = wait()
            assert remaining["total"]==1 and "静音" in remaining["items"][0]["fact_text"]
            answer = ask("first","我家客厅多少平米？")["answer"]
            assert "45" not in answer and "50" not in answer
            assert "45" in c.get("/history/first").text
            print("PASS live Qwen + Hindsight + shared GPU, 3 sessions, replace, selective forget, original retained")
    finally:
        with httpx.Client(trust_env=False, timeout=15) as c:
            result = c.delete("http://127.0.0.1:8888/v1/default/banks/"+bank)
            print("test bank cleanup",result.status_code)


if __name__=="__main__":
    main()
