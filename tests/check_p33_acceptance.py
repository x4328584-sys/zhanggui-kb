"""P33 计时恢复与实机隔离。全合成，不会回答封存题或连接服务。"""
import os
import json
from hashlib import sha256
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace

from app.query_process.manual_metrics import observe
from kb.eval.manual_audit import phase33_live as live, phase33_continuation as resume
from kb.query_process.context import QueryContext
from kb.eval.manual_audit import phase33_control as control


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


class AcceptanceResult(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.profile = "p26-subject"
        (self.root / "blind_ready.json").write_text(json.dumps({"app": "test"}), encoding="utf8")
        self.enterContext(patch.dict(os.environ, RAG_QUERY_PROFILE=self.profile, ZG_ACCEPT_RUN="test",
                                     ZG_ACCEPT_MEMORY_ONLY="1", ZG_MEMORY_USERS=""))
        self.enterContext(patch("logging.disable"))
        self.enterContext(redirect_stdout(StringIO()))
        self.trial = MagicMock(bound=True, checks={"owner_isolation": True, "recall_count": 0},
                               turns=[{"stream": True, "first_ms": 1, "final_ms": 2}], sids=[], tasks={})
        self.trial.mongo._client = None
        self.enterContext(patch.multiple(live, DEST=self.root, OUT=self.root, Trial=lambda _: self.trial,
                                         dialogue=lambda *_: None, active=lambda: [], revision=lambda: "test",
                                         current_query_tuning=lambda: live.PROFILES[self.profile]))

    def report(self):
        files = [p for p in self.root.glob("*.json") if p.name != "blind_ready.json"]
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_bytes())

    def test_failure_blocks_return_and_is_recorded(self):
        self.trial.checks["owner_isolation"] = False
        self.assertFalse(live.run("memory", self.profile, [], "test"))
        report = self.report()
        self.assertTrue(report["finished"] and report["cleaned"])
        self.assertEqual(report["failures"], ["owner_isolation"])
        self.assertIs(report["passed"], False)

    def test_command_fails_despite_successful_cleanup(self):
        self.trial.checks["owner_isolation"] = False
        with self.assertRaises(SystemExit) as stopped:
            live.execute(live.main)
        self.assertEqual(stopped.exception.code, 1)
        self.assertIs(self.report()["passed"], False)

    def test_command_passes_and_zero_metric_is_not_a_failed_check(self):
        self.assertIsNone(live.execute(live.main))
        self.assertIs(self.report()["passed"], True)

    def test_incomplete_run_fails_even_if_checks_and_cleanup_succeed(self):
        with patch.object(live, "dialogue", side_effect=RuntimeError("synthetic")):
            self.assertFalse(live.run("memory", self.profile, [], "test"))
        report = self.report()
        self.assertEqual(report["failures"], [])
        self.assertTrue(report["cleaned"])
        self.assertFalse(report["finished"])
        self.assertFalse(report["passed"])

    def test_cleanup_failure_blocks_command(self):
        self.trial.cleanup.side_effect = RuntimeError("synthetic")
        with self.assertRaises(SystemExit) as stopped:
            live.execute(live.main)
        self.assertEqual(stopped.exception.code, 1)
        report = self.report()
        self.assertFalse(report["cleaned"])
        self.assertFalse(report["passed"])

    def test_control_cannot_pass_with_failed_check(self):
        self.trial.settled.return_value = []
        self.trial.messages.return_value = [{"role": "assistant"}]
        self.trial.query.return_value = {"citations": [], "names": []}
        self.trial.check.side_effect = lambda key, value: self.trial.checks.update({key: bool(value)})
        with patch.multiple(control, Live=lambda: self.trial, revision=lambda: "test", DEST=self.root), \
             self.assertRaises(SystemExit) as stopped:
            control.execute(control.main)
        self.assertEqual(stopped.exception.code, 1)
        report = self.report()
        self.assertTrue(report["finished"])
        self.assertIn("history_memory", report["failures"])
        self.assertFalse(report["passed"])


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
