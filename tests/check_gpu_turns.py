"""不接外部服务，验证同卡调度、独立会话试用和盲测汇总。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from app.customer_memory import tei
from app.lm.gpu_gate import GpuTurns
from app.query_process.api import query_service as api
from app.query_process.tuning import current_query_tuning, PROFILES
from kb.eval.phase26 import validate_fresh as fresh


class Turns(unittest.IsolatedAsyncioTestCase):
    def test_bounded_priority(self):
        g = GpuTurns(2)
        tickets = [g.reserve() for _ in range(3)]
        order = []
        def product():
            with g.turn():
                order.append("product")
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(product)
            try:
                end = monotonic() + 2
                while not g.products and monotonic() < end:
                    sleep(.001)
                self.assertTrue(g.products)
                for i, ticket in enumerate(tickets):
                    with g.turn(ticket), g.turn():
                        order.append(i)
                future.result(timeout=2)
            finally:
                for t in tickets:
                    g.cancel(t)
        self.assertEqual(order, [0, 1, "product", 2])
        self.assertFalse(g.callbacks or g.products or g.owner)

    def test_disabled_and_exception(self):
        self.assertIsNone(GpuTurns(0).reserve())
        g = GpuTurns(3)
        with self.assertRaises(ValueError), g.turn(g.reserve()):
            raise ValueError()
        with g.turn():
            self.assertFalse(g.callbacks)
        self.assertIsNone(g.owner)
        for n in (-1, 33, True):
            self.assertRaises(ValueError, GpuTurns, n)

    async def test_timeout_keeps_worker_and_cancel_releases_ticket(self):
        g = GpuTurns(1)
        pool = tei.Inference(capacity=2, timeout=.04)
        release = Event()
        def block():
            release.wait(2)
            return []
        with patch.object(tei, "gpu_turns", g):
            try:
                with self.assertRaises(HTTPException) as caught:
                    await pool.call(block)
                self.assertEqual(caught.exception.status_code, 504)
                self.assertEqual(pool.inflight, 1)
                waiting = asyncio.create_task(pool.call(block))
                await asyncio.sleep(0)
                self.assertEqual(len(g.callbacks), 1)
                waiting.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiting
            finally:
                release.set()
                await pool.close()
                await asyncio.sleep(0)
            self.assertEqual(pool.inflight, 0)
            with self.assertRaises(RuntimeError):
                await pool.call(block)
            self.assertFalse(g.owner or g.callbacks or pool.inflight)
            self.assertFalse(pool.capacity.locked())

    @patch.dict(os.environ, ZG_TEI_BATCH_SIZE="3", ZG_TEI_MERGE_QUERIES="1")
    async def test_queued_short_queries_keep_order_and_capacity(self):
        g = GpuTurns(3)
        batches = []
        def dense(rows):
            batches.append(list(rows))
            return [[text] for text in rows]
        with patch.object(tei, "gpu_turns", g), patch.object(tei, "embed", dense):
            pool = tei.Inference(capacity=6, timeout=2)
            try:
                with g.turn():
                    values = ["a", "b", "c", "d", "e"*257, "f"]
                    tasks = [asyncio.create_task(pool.call(dense, [x])) for x in values]
                    await asyncio.sleep(0)
                    with self.assertRaises(HTTPException) as full:
                        await pool.call(dense, ["overflow"])
                    self.assertEqual(full.exception.status_code, 503)
                    self.assertEqual(pool.merged, 2)
                    tasks[1].cancel()
                results = await asyncio.gather(*tasks, return_exceptions=True)
                self.assertIsInstance(results[1], asyncio.CancelledError)
                for i in (0, 2, 3, 4, 5):
                    self.assertEqual(results[i], [[values[i]]])
                self.assertEqual(batches, [values[:3], ["d"], [values[4]], ["f"]])
                self.assertFalse(g.callbacks or pool.inflight or pool._pending)
            finally:
                await pool.close()

    @patch.dict(os.environ, ZG_P26_PREVIEW="1", ZG_P27_PREVIEW="1", RAG_QUERY_PROFILE="baseline")
    async def test_preview_requests_are_isolated(self):
        observed = {}
        async def run(state, emit, *, stream):
            await asyncio.sleep(0)
            observed[state["session_id"]] = await asyncio.to_thread(current_query_tuning)
            return {}
        service = api.QueryService(run, history_store=object(), execution_mode="live")
        sid = "p26_" + str(uuid4())
        self.assertIsNone(api.session_profile(service, sid))
        service.memory = SimpleNamespace(local=True)
        with patch.dict(os.environ, ZG_P26_PREVIEW="0"):
            self.assertIsNone(api.session_profile(service, sid))
        service.memory.local = False
        self.assertIsNone(api.session_profile(service, sid))
        service.memory.local = True
        ids = (sid, str(uuid4()), "p26_bad", "p27_"+str(uuid4()))
        with patch.object(service, "_prepare_final", return_value={}), \
                patch.object(service, "_commit_final", new_callable=AsyncMock) as commit:
            await asyncio.gather(*(service._run(s, api._Session(), api._Query(str(uuid4()), True),
                                               dict(session_id=s)) for s in ids))
            self.assertEqual(commit.await_count, len(ids))
        self.assertIs(observed[sid], PROFILES["p26-subject"])
        self.assertTrue(all(observed[s] is None for s in ids[1:3]))
        self.assertIs(observed[ids[3]], PROFILES["p27-manual"])
        self.assertIsNone(current_query_tuning())

    async def test_blind_only_aggregates(self):
        rows = [dict(question="private-question", evidence=[])] * 2
        result = dict(answer_status="generated", context_chunks=[{}], answer="private-answer")
        value = dict(abstain=True, unsupported=False, citations=False, complete=False, model=True)
        with patch.object(fresh, "ask", AsyncMock(return_value=(result, {"user_first_delta": 42}))), \
                patch.object(fresh, "judge", AsyncMock(side_effect=[ValueError(), value, value])):
            report = await fresh.compare(None, "baseline", rows, {})
        self.assertNotIn("private-", str(report))
        self.assertEqual(report["negative_success"], 2)
        self.assertEqual(report["first_delta_ms"]["n"], 2)


if __name__ == "__main__":
    unittest.main()
