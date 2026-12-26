"""在临时项目中验证门禁。只派生合成脚本，不调用项目清单。"""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import textwrap
import unittest
from unittest.mock import patch

import run_offline_checks as gate


class OfflineRunnerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.tests = self.root / "tests"
        self.tests.mkdir()
        self.rows = []

    def script(self, name, body, *, status="approved", group="core", timeout=12):
        filename = f"check_{name}.py"
        (self.tests / filename).write_text(textwrap.dedent(body), encoding="utf-8")
        self.rows.append(dict(script=filename, status=status, group=group,
                              args=[], timeout=timeout, reason="synthetic"))

    def invoke(self, expected, *argv):
        (self.tests / "offline_checks.json").write_text(json.dumps(self.rows), encoding="utf-8")
        buf = io.StringIO()
        reports = self.root / "outputs/offline_checks"
        old = set(reports.glob("*/report.json"))
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = gate.main(list(argv), self.root)
        path, = set(reports.glob("*/report.json")) - old
        text = path.read_text(encoding="utf-8")
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", buf.getvalue() + text)
        self.assertNotIn(str(self.root), buf.getvalue() + text)
        report = json.loads(text)
        self.assertEqual((rc, report["exit_code"]), (expected, expected))
        return report

    def test_scope_and_manifest(self):
        self.script("a", "print('SYNTHETIC_PRIVATE_MARKER')")
        self.script("b", "pass", group="extra")
        self.script("c", "raise RuntimeError", status="pending_audit")
        self.script("d", "raise RuntimeError", status="excluded")
        self.assertEqual(self.invoke(0)["counts"]["passed"], 2)
        self.assertEqual(self.invoke(0, "--group", "core")["counts"]["selected"], 1)
        self.assertEqual(self.invoke(0, "--only", "check_b.py")["scripts"][0]["script"], "check_b.py")
        for argv in (("--only", "check_c.py"), ("--only", "check_d.py"), ("--only", "../check_a.py"),
                     ("--group", "none"), ("--group", "core", "--only", "check_b.py"), ("--live",)):
            self.assertEqual(self.invoke(2, *argv)["scripts"], [])
        self.rows[0]["args"] = ["--live"]
        self.invoke(2)
        self.rows[0]["args"] = []
        self.rows.append(self.rows[0])
        self.invoke(2)
        self.rows.pop()
        (self.tests / "check_extra.py").touch()
        self.assertEqual(self.invoke(2, "--only", "check_a.py")["reason"], "unregistered_script")
        (self.tests / "check_a.py").unlink()
        self.invoke(2)
        self.rows.clear()
        self.invoke(2)

    def test_deployment_templates_are_scoped_and_required(self):
        templates = ("deploy/milvus/compose.yaml", "deploy/minio/compose.yaml")
        for relative in templates:
            path = self.root / relative
            path.parent.mkdir(parents=True)
            path.write_text("services: {}", encoding="utf-8")
            path.with_name("private.yaml").touch()
            path.with_name("fixture.txt").touch()
            path.with_name("fixture.txt").rename(path.with_name(".env"))
        self.script("deploy_offline", "pass")
        self.script("unrelated", "pass")
        for name, expected in (("check_deploy_offline.py", templates), ("check_unrelated.py", ())):
            with tempfile.TemporaryDirectory() as directory:
                work = gate.workspace(self.root, Path(directory), name)
                copied = {p.relative_to(work).as_posix() for p in (work / "deploy").rglob("*") if p.is_file()}
                self.assertEqual(copied, set(expected))
        (self.root / templates[0]).unlink()
        report = self.invoke(2, "--only", "check_deploy_offline.py")
        self.assertEqual(report["reason"], "invalid_fixture")
        self.assertEqual(report["scripts"], [])

    def test_isolated_env_and_descendant(self):
        config = self.root / "fixture.txt"
        config.write_text("SYNTHETIC_GATE_VAR=SYNTHETIC_PRIVATE_MARKER", encoding="utf-8")
        config.rename(self.root / ".env")
        (self.root / "probe.py").write_text("ok = True", encoding="utf-8")
        self.script("env", """
            from pathlib import Path
            import asyncio, os, probe
            from dotenv import find_dotenv, load_dotenv
            assert Path(probe.__file__).parent == Path.cwd()
            assert not (Path.cwd()/".env").exists()
            assert not find_dotenv() and not load_dotenv()
            assert not load_dotenv(Path.cwd()/".env")
            assert not os.getenv("SYNTHETIC_GATE_VAR")
            assert os.environ["CUDA_VISIBLE_DEVICES"] == ""
            asyncio.run(asyncio.sleep(0))
        """)
        self.script("nested", """
            import subprocess, sys
            subprocess.run([sys.executable, "-c", "import asyncio; asyncio.run(asyncio.sleep(0))"],
                           check=True)
        """)
        with patch.dict(os.environ, SYNTHETIC_GATE_VAR="SYNTHETIC_PRIVATE_MARKER"):
            self.assertEqual(self.invoke(0)["scripts"][1]["guarded_processes"], 2)
        self.script("leak", f"""
            from dotenv import load_dotenv
            try:
                load_dotenv({str(self.root / '.env')!r})
            except PermissionError:
                pass
        """)
        self.assertEqual(self.invoke(1, "--only", "check_leak.py")["scripts"][0]["blocked_reason"], "env_read")

    def test_caught_violations_and_failure_details(self):
        for kind, action in (("connect", "socket.socket().connect(('127.0.0.1', 1))"),
                             ("listen", "socket.socket().bind(('127.0.0.1', 0))"),
                             ("dns", "socket.getaddrinfo('localhost', 1)")):
            self.script(kind, f"""
                import socket
                try:
                    {action}
                except OSError:
                    pass
            """)
        self.script("descendant", """
            import subprocess, sys
            subprocess.run([sys.executable, "-c", "import socket; socket.socket().bind(('127.0.0.1',0))"],
                           capture_output=True)
        """)
        self.script("assertion", "print('SYNTHETIC_PRIVATE_MARKER' * 8000)\nraise AssertionError('SYNTHETIC_PRIVATE_MARKER')")
        self.script("last", "pass")
        rows = self.invoke(1)["scripts"]
        self.assertEqual([r["blocked_reason"] for r in rows[:4]],
                         ["network_connect", "network_listen", "network_dns", "network_listen"])
        self.assertEqual(rows[0]["exit_code"], 0)
        self.assertEqual(rows[4]["failure_location"], "check_assertion.py:2")
        self.assertEqual(rows[4]["error_type"], "AssertionError")
        self.assertEqual(rows[5]["status"], "passed")

    def test_timeout_tree(self):
        self.script("slow", """
            import subprocess, sys, time
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(45)"])
            time.sleep(45)
        """, timeout=2)
        self.script("next", "pass")
        report = self.invoke(1)
        row = report["scripts"][0]
        self.assertEqual(row["guarded_processes"], 2)
        self.assertEqual(row["blocked_reason"], "timeout")
        self.assertLess(row["duration_ms"], 14000)
        self.assertEqual(report["scripts"][1]["status"], "passed")

    def test_syntax_and_child_without_guard(self):
        self.script("indent", "pass")
        (self.tests / "check_indent.py").write_text(" pass\n", encoding="utf-8")
        for index, flag in enumerate(("-S", "-BS", "-uE", "-BI")):
            self.script(f"child_{index}", f"""
                import sys, subprocess
                try:
                    subprocess.run([sys.executable, "-X", "utf8", "{flag}", "-c", "pass"])
                except PermissionError:
                    pass
            """)
        self.script("argument", """
            import sys, subprocess
            subprocess.run([sys.executable, "-B", "-c", "pass", "-BS"], check=True)
        """)
        first, *blocked, last = self.invoke(1)["scripts"]
        self.assertEqual(first["error_type"], "IndentationError")
        self.assertEqual(first["failure_location"], "check_indent.py:1")
        self.assertEqual(len(blocked), 4)
        for row in blocked:
            self.assertEqual(row["blocked_reason"], "child_process")
            self.assertEqual(row["guarded_processes"], 1)
        self.assertEqual((last["status"], last["guarded_processes"]), ("passed", 2))

    def test_runner_error_stops_dispatch(self):
        self.script("one", "pass")
        self.script("two", "pass")
        with patch.object(gate, "run_one", side_effect=OSError("SYNTHETIC_PRIVATE_MARKER")) as run:
            self.assertEqual(self.invoke(2)["reason"], "runner_error")
            self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
