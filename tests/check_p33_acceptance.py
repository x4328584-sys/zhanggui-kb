"""P33 计时恢复与实机隔离。全合成，不会回答封存题或连接服务。"""
import os
import json
from hashlib import sha256
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from app.query_process.manual_metrics import observe
from kb.eval.manual_audit import phase33_live as live, phase33_continuation as resume
from kb.query_process.context import QueryContext


class Timing(unittest.IsolatedAsyncioTestCase):
    async def test_zero_and_missing(self):
        seen=[]
        async def push(event,data):
            seen.append([event,data["text"]])
        async def pass_through(state,context):
            await context.emit("delta",dict(text=" "))
            await context.emit("delta",dict(text="可见"))
            return state
        graph=resume.TimedGraph(SimpleNamespace(ainvoke=pass_through))
        ctx=QueryContext(emit=push)
        with patch.object(resume,"perf_counter_ns",side_effect=[100,200,400,600,700,900]):
            for n in (0,1):
                with observe("test") as m:
                    if not n:
                        m.values["first_visible_ms"]=0
                    self.assertEqual(await graph.ainvoke({"a":n},context=ctx),{"a":n})
                self.assertEqual(m.values["first_visible_ms"],.0001)
                self.assertEqual(m.values["total_ms"],.0003)
        self.assertEqual((graph.zero_clock,graph.missing_clock),(1,1))
        self.assertEqual(seen,[["delta"," "],["delta","可见"]]*2)
        self.assertIs(ctx.emit,push)

    def test_aggregate_excludes_error_time(self):
        rows={p:[resume.failure(),{**resume.failure(),"first_visible_ms":2,"total_ms":4,
                                   "error":0,"passed":True}] for p in resume.PROFILES}
        summary=resume.groups(rows)
        for group in summary["vs_p26"].values():
            self.assertEqual(group["passed"],1)
            self.assertEqual(group["error"],1)
            self.assertEqual(group["first"],dict(n=1,p50_ms=2,p95_ms=2))
        self.assertEqual(summary["p33_vs_p32"]["common_pass"],1)
        self.assertNotIn("rows",summary)


class Transport(unittest.TestCase):
    def test_local_authorization_only(self):
        with live.Local("fake") as client:
            self.assertEqual(client.build_request("GET","/history/id").headers["Authorization"],"Bearer fake")
            self.assertNotIn("Authorization",client.build_request("GET",live.BANKS).headers)
            for url in ("https://example.org","http://127.0.0.1:8001","http://127.0.0.1:8888/health"):
                with self.assertRaises(ValueError):
                    client.build_request("GET",url)

    def test_temporary_owners_are_distinct_and_verified(self):
        keys={x:ch*64 for x,ch in (("manual","a"),("memory","b"))}
        mapping={sha256(k.encode()).hexdigest():"accept_"+"1"*32+"/"+name for name,k in keys.items()}
        with patch.dict(os.environ,ZG_ACCEPT_RUN="1"*32,ZG_MEMORY_USERS=json.dumps(mapping),
                        ZG_ACCEPT_MANUAL=keys["manual"],ZG_ACCEPT_MEMORY=keys["memory"]):
            self.assertNotEqual(live.temporary("manual")[0],live.temporary("memory")[0])
            os.environ["ZG_ACCEPT_MANUAL"]=keys["memory"]
            with self.assertRaises(ValueError):
                live.temporary("manual")

    def test_frame_time_preserves_all_bytes(self):
        lines=['event: progress','data: {}','event: delta','data: {"text":" "}',
               'data: {"text":"甲"}','data: {"text":"乙"}','event: final','data: {}']
        stream=SimpleNamespace(first=None,final=None)
        meter=live.TimeStream(SimpleNamespace(iter_lines=lambda:iter(lines)),stream)
        with patch.object(live,"perf_counter_ns",side_effect=[1,2,3,4,5]):
            self.assertEqual(list(meter.iter_lines()),lines)
        self.assertEqual((stream.first,stream.final),(3,5))


if __name__=="__main__":
    unittest.main()
