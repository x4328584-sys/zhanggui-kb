"""在临时项目中验证门禁。只派生合成脚本，不调用项目清单。"""
import contextlib
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest
from unittest.mock import patch

import ci_checks
import ci_git
import ci_policy
import ci_static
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

    def test_ci_syntax_does_not_echo_source(self):
        path = self.root / "example.py"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            path.write_text("value = 'SYNTHETIC_PRIVATE_MARKER\\q'\n", encoding="utf-8")
            self.assertEqual(ci_checks.syntax([path]), 0)
            path.write_text("if SYNTHETIC_PRIVATE_MARKER\n", encoding="utf-8")
            self.assertEqual(ci_checks.syntax([path]), 1)
        self.assertIn("Warning", buf.getvalue())
        self.assertIn("SyntaxError", buf.getvalue())
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", buf.getvalue())

    def test_ci_report_rejects_partial_or_inconsistent_results(self):
        self.script("a", "pass")
        self.script("b", "pass")
        before = self.invoke(0)
        path, = self.root.glob("outputs/offline_checks/*/report.json")
        self.assertEqual(ci_checks.checked_report(self.root), before)
        rows = before["scripts"]
        for change in (dict(scope="group/core"), dict(scripts=rows[:1]), dict(scripts=rows[::-1]),
                       dict(scripts=rows + rows), dict(scripts=[rows[0], rows[0]]),
                       dict(counts={**before["counts"], "executed": 1}), dict(exit_code=1)):
            path.write_text(json.dumps({**before, **change}), encoding="utf-8")
            with self.assertRaises(ValueError):
                ci_checks.checked_report(self.root)
        for change in (dict(guarded_processes=0), dict(blocked_reason="network_connect"),
                       dict(exit_code=1), dict(failure_location="private/path.py:1")):
            data = deepcopy(before)
            data["scripts"][0].update(change)
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                ci_checks.checked_report(self.root)
        path.write_text(json.dumps(before), encoding="utf-8")
        extra = path.parents[1] / "20010101_000000_bbbbbbbb/report.json"
        extra.parent.mkdir()
        extra.write_bytes(path.read_bytes())
        with self.assertRaises(ValueError):
            ci_checks.checked_report(self.root)
        extra.unlink()
        path.unlink()
        with self.assertRaises(ValueError):
            ci_checks.checked_report(self.root)

    def test_ci_failed_report_keeps_diagnostics_only(self):
        self.script("fail", "raise ValueError('SYNTHETIC_PRIVATE_MARKER')")
        expected = self.invoke(1)
        path, = self.root.glob("outputs/offline_checks/*/report.json")
        data = deepcopy(expected)
        data["stdout"] = data["scripts"][0]["message"] = "SYNTHETIC_PRIVATE_MARKER"
        path.write_text(json.dumps(data), encoding="utf-8")
        output, summary = self.root / "step.txt", self.root / "summary.md"
        env = dict(GITHUB_OUTPUT=output, GITHUB_STEP_SUMMARY=summary, RUNNER_TEMP=self.root)
        self.assertEqual(ci_checks.publish(self.root, env), 1)
        saved = Path(output.read_text(encoding="utf-8").strip().removeprefix("report="))
        self.assertNotEqual(path, saved)
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), expected)
        self.assertEqual(expected["scripts"][0]["error_type"], "ValueError")
        self.assertIn("Failed 1", summary.read_text(encoding="utf-8"))
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", summary.read_text(encoding="utf-8"))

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


class StaticGateTests(unittest.TestCase):
    def test_secret_patterns_including_templates_and_encoded_text(self):
        def codes(name, raw):
            return {code for _, code in ci_policy.findings(name, raw)}

        for name in (".env", ".ENV.dev", "app/.env.test", ".local/cache", "dir/.LOCAL/data",
                     "dir/cert.p12", "config/client.key"):
            self.assertTrue(codes(name, b""))
        self.assertFalse(codes("app/.env.example", b"KEY=\n"))
        marker = b"SYNTHETIC_PRIVATE_MARKER"
        for value, code in (
            (b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----", "private-key"),
            (b"mongodb+srv://user:" + marker + b"@db.invalid", "database-uri"),
            (b"milvus://user:" + marker + b"@db.invalid", "database-uri"),
            (b"https://user:" + marker + b"@db.invalid", "database-uri"),
            (b"x-amz-signature" + b"=" + marker, "signed-url"),
            (b"ghp_" + marker, "api-key"), (b"sk-" + marker, "api-key"),
            (b"AKIA" + b"A" * 16, "api-key"),
        ):
            for name in ("app/.env.example", "tests/check_logging.py", "dir/other.txt"):
                self.assertIn(code, codes(name, value))
                self.assertIn(code, codes(name, value.decode().encode("utf-16")))
        self.assertFalse(codes("x", b"mongodb://test:" + b"$" + b"{DB_PASSWORD}@db.invalid"))
        self.assertFalse(codes("x", b"X-Amz-Signature" + b"="))

    def test_secret_exception_is_exact_and_diagnostics_are_private(self):
        line = b"X-Amz-Signature" + b"=SYNTHETIC_PRIVATE_MARKER"
        key = ci_policy.sha256(line).hexdigest()
        with patch.dict(ci_policy.SAMPLE_SIGNATURES, {"sample.py": key}):
            self.assertFalse(list(ci_policy.findings("sample.py", line)))
            self.assertTrue(list(ci_policy.findings("sample.py", line + b"2")))
            self.assertTrue(list(ci_policy.findings("other.py", line)))
        buf = io.StringIO()
        with patch.object(ci_git, "blobs", return_value=[("test.txt", b"ok\n" + line)]), \
                contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            self.assertEqual(ci_checks.main(["secrets", "--staged"]), 1)
        self.assertIn("test.txt:2 [signed-url]", buf.getvalue())
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", buf.getvalue())
        self.assertNotIn("::error", ci_policy.display("a\n::error::x"))

    def test_index_and_transient_versions(self):
        oid = b"a" * 40
        status = b"100644 " + oid + b" 0\t"
        with patch.object(ci_git, "git", side_effect=[
            b"a.py\0", status + b"a.py\0" + status + b"b.py\0",
        ]):
            self.assertEqual(list(ci_git.index_entries(True)), [("a.py", oid)])
        with patch.object(ci_git, "git", side_effect=[
            b"commit\n", b":000000 100644 " + b"0" * 40 + b" " + oid + b" A\0old.env\0",
        ]):
            self.assertEqual(list(ci_git.revisions("base")), [("old.env", oid)])
        with patch.object(ci_git, "git", side_effect=[oid + b" blob 3\n", oid + b" blob 3\nabc\n"]):
            self.assertEqual(list(ci_git.blobs([(".env", oid), ("b.py", oid)])),
                             [(".env", b"abc"), ("b.py", b"abc")])
        with patch.object(ci_git, "git", return_value=b""):
            with self.assertRaises(ValueError):
                list(ci_git.blobs([("a.py", oid)]))

    def test_first_push_checks_file_added_and_deleted_before_head(self):
        oid = b"a" * 40
        version = b":000000 100644 " + b"0" * 40 + b" " + oid + b" A\0gone.txt\0"
        data = b"ghp_" + b"SYNTHETIC_PRIVATE_MARKER"
        header = oid + b" blob " + str(len(data)).encode() + b"\n"
        buf = io.StringIO()
        # 当前索引无此文件。第一笔提交新增、第二笔已删除，AMT 过滤仅返回新增版本。
        with patch.object(ci_git, "git", side_effect=[
            b"", b"tree\n", version, header, header + data + b"\n",
        ]) as calls, contextlib.redirect_stdout(buf):
            self.assertEqual(ci_policy.secrets(base="empty-tree"), 1)
        self.assertIn("gone.txt:1 [api-key]", buf.getvalue())
        self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", buf.getvalue())
        self.assertIn("HEAD", calls.call_args_list[2].args)
        self.assertIn("--root", calls.call_args_list[2].args)

    def test_protected_paths_and_summary(self):
        names = ["AGENTS.md", "app/AGENTS.md", ".github/workflows/a.yml", ".gitignore",
                 "app/.gitignore", "tests/data/.gitattributes",
                 ".agents/skills/aicr/SKILL.md", "tests/ci_checks.py", "tests/ci_link_baseline.toml",
                 "tests/offline_guard.py", "tests/offline_checks.json", "tests/run_offline_checks.py",
                 "requirements-ci.lock.txt", ".githooks/pre-commit.sh"]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "summary.md"
            with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(path)), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ci_policy.protected(["docs/index.md"]), 0)
                self.assertFalse(path.exists())
                self.assertEqual(ci_policy.protected([*names, "another.py", "tests/ci_<bad>.py"]), 0)
            summary = path.read_text(encoding="utf8")
        self.assertIn("🔴 P0", summary)
        self.assertNotIn("<bad>", summary)
        self.assertNotIn("another.py", summary)
        for name in names:
            self.assertIn(name, summary)

    def test_links_use_tracked_targets_and_bound_historical_counts(self):
        docs = {
            "docs/说明.md": "[a](../app/名%20称.py?q=1#x) ![b](img.png) [c](../app/) [d](#anchor)\n"
                          "[e](https://example.org) [f][ref] [g](gone.md)\n\n[ref]: gone.md\n"
                          "\n~~~\n[example](unused)\n~~~\n",
            "README.md": "[bad](../outside.md)",
            "app/AGENTS.md": "[x](../docs/说明.md)",
        }
        files = set(docs) | {"app/名 称.py", "docs/img.png"}
        total, missing = ci_static.missing_links(files, docs.__getitem__)
        self.assertEqual(total, 7)
        self.assertEqual(len(list(ci_static.link_errors(missing, {}))), 3)
        key, = missing["docs/说明.md"]
        allowed = {"docs/说明.md": {key: 1}}
        self.assertEqual(len(list(ci_static.link_errors(missing, allowed))), 2)
        docs["docs/说明.md"] = "[x](other.md)"
        _, changed = ci_static.missing_links(files, docs.__getitem__)
        self.assertEqual(len(list(ci_static.link_errors(changed, allowed))), 2)

    def test_ruff_only_new_rows_and_no_source(self):
        diff = (b"diff --git a/a.py b/a.py\n@@ -5 +5,2 @@\n+value\n+other\n"
                b"@@ -9,2 +10,0 @@\n-removed\n"
                b"diff --git a/b.py b/b.py\n@@ -1 +1 @@\n+added\n")
        self.assertEqual(ci_static.added_lines(["a.py", "b.py"], diff),
                         {"a.py": [range(5, 7)], "b.py": [range(1, 2)]})
        with self.assertRaises(ValueError):
            ci_static.added_lines(["a.py"], diff)
        for row, expected in ((4, 0), (5, 1), (6, 1), (7, 0)):
            data = [{"filename": str(Path.cwd() / "a.py"), "code": "F821",
                     "location": {"row": row}, "message": "SYNTHETIC_PRIVATE_MARKER"}]
            proc = subprocess.CompletedProcess([], 1, json.dumps(data).encode(), b"")
            buf = io.StringIO()
            with patch.object(ci_git, "git", side_effect=[b"a.py\0b.py\0", diff]), \
                    patch.object(subprocess, "run", return_value=proc), contextlib.redirect_stdout(buf):
                self.assertEqual(ci_static.lint("base"), expected)
            self.assertNotIn("SYNTHETIC_PRIVATE_MARKER", buf.getvalue())

    def test_dependency_profiles_warn_without_mutating(self):
        expected = ci_static.pins("# locks\nMy_pkg==2.0\nb==1.0+cu128\nc==3\n")
        self.assertEqual(ci_static.drift(expected, {"my-pkg": "2.0", "b": "1.0", "extra": "1"}),
                         {"b": "different", "c": "missing"})
        for text in ("", "a>=2", "a_b==1\na-b==1"):
            with self.assertRaises(ValueError):
                ci_static.pins(text)
        with patch.object(Path, "read_text", side_effect=["x==1", "x==2"]), \
                patch.object(ci_static.metadata, "distributions", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(ci_static.deps("cuda"), 0)
        self.assertIn("::warning::", out.getvalue())


if __name__ == "__main__":
    unittest.main()
