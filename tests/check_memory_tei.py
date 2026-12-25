"""模拟 10 个独立回调与本地双向量检索同时运行，不依赖显卡或网络。"""
import asyncio
import os
import secrets
import threading
import time
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.customer_memory import tei
from app.lm.gpu_gate import inference_lock
from kb.import_process.bge_embeddings import _inference_lock as lock1
from app.lm.reranker_utils import _inference_lock as lock2


async def run():
    app = FastAPI()
    secret = secrets.token_hex(32)
    with patch.dict(os.environ, ZG_TEI_SECRET=secret):
        tei.install(app)
    assert lock1 is lock2 is inference_lock
    threads = set()
    def inference(rows):
        with inference_lock:
            threads.add(threading.current_thread().name)
            time.sleep(.012)
            return [[0.0] * 1024 for _ in rows]
    def score(query, texts):
        inference(texts)
        return [{"index": 0, "score": 0.9}]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1/internal/") as c:
        assert (await c.get("embedding/info")).status_code == 403
        c.auth = ("hindsight", secret)
        assert (await c.get("embedding/info")).json()["dimension"] == 1024
        assert (await c.get("reranker/info", headers={"Origin":"http://127.0.0.1"})).status_code == 403
        assert (await c.post("embedding/embed", json={"inputs": []})).status_code == 422
        async def recall(i):
            r = await c.post("embedding/embed", json={"inputs": [str(i)]})
            assert len(r.json()[0]) == 1024
            r = await c.post("reranker/rerank", json={"query": "型号", "texts":["手册"]})
            assert r.json()[0]["index"] == 0
        async def mixed(i):
            await asyncio.gather(recall(i), asyncio.to_thread(inference, ["test"]))
        with patch.object(tei, "embed", inference), patch.object(tei, "rerank", score):
            await asyncio.wait_for(asyncio.gather(*(mixed(i) for i in range(10))), 5)
        assert any(t.startswith("tei-inference") for t in threads)
        assert threading.current_thread().name not in threads
    await app.state.tei.close()
    pool = tei.Inference(capacity=1, timeout=.01)
    try:
        for status in [504, 503]:
            try:
                await pool.call(time.sleep, .15)
                raise AssertionError("expected overload or timeout")
            except HTTPException as exc:
                assert exc.status_code == status
    finally:
        await pool.close()
    print("PASS 10 parallel callbacks and local queries, shared lock, off-loop execution, timeout/backpressure")


if __name__ == "__main__":
    asyncio.run(run())
