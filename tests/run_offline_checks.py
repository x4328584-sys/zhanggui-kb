"""只运行显式批准的离线入口。用当前解释器，每项独立进程，按真实退出码汇总。"""
import argparse
from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

from offline_job import Job


ROOT = Path(__file__).resolve().parents[1]
FILE = re.compile(r"check_[a-z0-9_]+\.py")
GROUP = re.compile(r"[a-z][a-z0-9_]*")
BLOCKS = ("network_connect", "network_listen", "network_dns", "env_read", "child_process")
ERRORS = {"AssertionError", "ImportError", "ModuleNotFoundError", "RuntimeError", "KeyError",
          "TypeError", "ValueError", "OSError", "FileNotFoundError", "PermissionError",
          "NameError", "SyntaxError", "IndentationError", "TabError", "AttributeError",
          "IndexError", "TimeoutError", "UnicodeError"}
BOOT = """import os, runpy, sys
from pathlib import Path
if not (Path(os.environ["OFFLINE_MARKER"]) / ("ready-" + str(os.getpid()))).is_file():
    sys.exit(125)
sys.argv = sys.argv[1:]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class GateError(Exception):
    """只使用固定原因代码。"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise GateError("invalid_arguments")


def select(root, argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--group", metavar="GROUP")
    choice.add_argument("--only", metavar="SCRIPT")
    args = parser.parse_args(argv)
    tests = root / "tests"
    rows = json.loads((tests / "offline_checks.json").read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise GateError("invalid_manifest")
    disk = {p.name for p in tests.glob("check_*.py") if p.is_file()}
    seen = set()
    selected = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"script", "status", "group", "args", "timeout", "reason"}:
            raise GateError("invalid_entry")
        name, group, status = row["script"], row["group"], row["status"]
        if (not FILE.fullmatch(name) or not GROUP.fullmatch(group)
                or status not in ("approved", "excluded", "pending_audit")
                or not isinstance(row["reason"], str) or not row["reason"].strip()
                or type(row["timeout"]) is not int or not 1 <= row["timeout"] <= 900
                or row["args"] != []):
            raise GateError("invalid_entry")
        if name in seen:
            raise GateError("duplicate_entry")
        seen.add(name)
        if name not in disk or (tests / name).is_symlink():
            raise GateError("missing_or_linked_file")
        if status == "approved":
            if name.endswith("_live.py"):
                raise GateError("live_entry")
            if (args.group is None or group == args.group) and (args.only is None or name == args.only):
                selected.append(row)
    if disk != seen:
        raise GateError("unregistered_script")
    if not selected:
        raise GateError("no_approved_selection")
    counts = Counter(row["status"] for row in rows)
    summary = {s: counts[s] for s in ("approved", "pending_audit", "excluded")}
    summary.update(registered=len(rows), selected=len(selected))
    scope = "only/" + args.only if args.only else "group/" + args.group if args.group else "all"
    return selected, summary, scope


def sources(root):
    """固定源码范围。拒绝跟随链接，禁止把项目输出、配置和数据带入工作区。"""
    for folder in (".", "app", "kb", "utils", "tests", "deploy", ".agents/skills/aicr/scripts"):
        start = root / folder
        if not start.is_dir() or start.resolve() != start:
            continue
        for path, dirs, names in os.walk(start):
            base = Path(path)
            dirs[:] = [d for d in dirs if folder != "." and d.isidentifier()
                       and d not in {"__pycache__", "output", "outputs", "data", "models", "tmp"}
                       and (base / d).resolve() == base / d]
            for name in names:
                p = base / name
                if name.startswith(".") or p.is_symlink() or not p.is_file():
                    continue
                if p.suffix == ".py" or (p.suffix == ".html" and folder == "kb"):
                    yield p


FIXTURES = {
    "check_deploy_offline.py": ("deploy/milvus/compose.yaml", "deploy/minio/compose.yaml"),
    "check_manual_audit.py": ("kb/eval/manual_audit/cases.json",),
    "check_p29_pairs.py": ("kb/eval/manual_audit/phase29_pairs.json",),
    "check_integration_runner.py": ("tests/fixtures/images/page_3_image_9.jpg",),
}


def workspace(root, scratch, script):
    work = scratch / "repo"
    for source in sources(root):
        dest = work / source.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    for relative in FIXTURES.get(script, ()):
        source = root / relative
        if source.resolve() != source or not source.is_file():
            raise GateError("invalid_fixture")
        dest = work / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    boot = scratch / "boot"
    boot.mkdir()
    here = Path(__file__).resolve().parent
    shutil.copyfile(here / "offline_guard.py", boot / "sitecustomize.py")
    shutil.copyfile(here / "offline_job.py", boot / "offline_job.py")
    return work


def environment(work, scratch):
    marker = scratch / "markers"
    marker.mkdir()
    home = scratch / "home"
    home.mkdir()
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT",
                                      "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS") if k in os.environ}
    for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "TMPDIR"):
        env[k] = str(home)
    paths = [str(Path(sys.executable).parent), *os.defpath.split(os.pathsep)]
    if os.name == "nt":
        paths.extend([str(Path(os.environ["SYSTEMROOT"]) / "System32"),
                      str(Path(sys.base_prefix) / "Library/bin")])
    env.update(PATH=os.pathsep.join(paths), PYTHONPATH=os.pathsep.join([str(scratch / "boot"), str(work)]),
               PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONUTF8="1",
               CUDA_VISIBLE_DEVICES="", NVIDIA_VISIBLE_DEVICES="none", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false",
               OFFLINE_MARKER=str(marker))
    return env


def diagnostics(tail, work):
    # 仅允许工作区内实际存在的源码文件、数字行号和固定异常名。
    lines = tail.decode("utf-8", errors="replace")
    types = re.findall(r"(?m)^([A-Za-z]+Error)(?::|\s*$)", lines)
    frames = re.findall(r'File "([^"\r\n]{1,512}\.py)", line ([1-9]\d{0,6})', lines)
    location = None
    names = {p.name for p in work.rglob("*.py") if re.fullmatch(r"\w+\.py", p.name)}
    for path, line in reversed(frames):
        p = Path(path)
        if p.is_relative_to(work) and ".." not in p.parts and p.name in names:
            location = f"{p.name}:{line}"
            break
    return next((t for t in reversed(types) if t in ERRORS), None), location


def drain(pipe, tail):
    with pipe:
        for chunk in iter(lambda: pipe.read(16384), b""):
            tail.extend(chunk)
            del tail[:-65536]


def execute(work, scratch, row):
    env = environment(work, scratch)
    script = work / "tests" / row["script"]
    if not script.is_file():
        raise GateError("missing_copy")
    job = Job() if os.name == "nt" else None
    if job:
        env["OFFLINE_JOB"] = job.name
    proc = reader = None
    tail = bytearray()
    timed_out = False
    start = time.monotonic()
    try:
        proc = subprocess.Popen([sys.executable, "-X", "utf8", "-c", BOOT, str(script), *row["args"]],
                                env=env, cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, start_new_session=not job)
        reader = threading.Thread(target=drain, args=(proc.stdout, tail), daemon=True)
        reader.start()
        while proc.poll() is None:
            remaining = row["timeout"] - (time.monotonic() - start)
            if remaining <= 0:
                timed_out = True
                break
            try:
                proc.wait(timeout=min(10, remaining))
            except subprocess.TimeoutExpired:
                print(f"等待 {script.name} 已用 {time.monotonic()-start:.1f}s", flush=True)
    finally:
        try:
            if job:
                job.finish()
            elif proc:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        finally:
            if proc:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=5)
            if reader:
                reader.join(timeout=5)
                if reader.is_alive():
                    raise GateError("pipe_cleanup")
    marker = scratch / "markers"
    guarded = len(list(marker.glob("ready-*")))
    if not guarded or proc.returncode == 125:
        raise GateError("guard_startup")
    reason = "timeout" if timed_out else next((r for r in BLOCKS if (marker / r).exists()), None)
    ok = proc.returncode == 0 and reason is None
    error, location = (None, None) if ok else diagnostics(tail, work)
    return dict(script=script.name, status="passed" if ok else "failed",
                exit_code=proc.returncode, duration_ms=round((time.monotonic()-start)*1000),
                guarded_processes=guarded, error_type="TimeoutError" if timed_out else error,
                failure_location=location, blocked_reason=reason)


def run_one(root, row):
    with tempfile.TemporaryDirectory(prefix="zg-gate-") as directory:
        scratch = Path(directory).resolve()
        if scratch.is_relative_to(root):
            raise GateError("temp_inside_project")
        return execute(workspace(root, scratch, row["script"]), scratch, row)


def main(argv=None, root=ROOT):
    started = time.monotonic()
    results = []
    report = dict(status="error", isolation="python_guard", scripts=results, scope=None, counts={})
    code = 2
    print("开始离线检查，核对清单", flush=True)
    try:
        selected, counts, scope = select(root, argv)
        report.update(scope=scope, counts=counts)
        print(f"范围 {scope} 登记 {counts['registered']} 批准 {counts['approved']} "
              f"待审 {counts['pending_audit']} 排除 {counts['excluded']} 选中 {len(selected)}", flush=True)
        for i, row in enumerate(selected, 1):
            print(f"[{i}/{len(selected)}] 开始 {row['script']}", flush=True)
            result = run_one(root, row)
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
        code = int(any(r["status"] == "failed" for r in results))
        report["status"] = "failed" if code else "passed"
    except GateError as exc:
        report["reason"] = str(exc)
    except Exception as exc:
        report["reason"] = "runner_error"
        report["error_type"] = type(exc).__name__
    passed = sum(r["status"] == "passed" for r in results)
    report["counts"].update(executed=len(results), passed=passed, failed=len(results)-passed)
    report.update(exit_code=code, duration_ms=round((time.monotonic()-started)*1000))
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8]
    path = root / "outputs" / "offline_checks" / run_id / "report.json"
    try:
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        print("门禁报告写入失败", flush=True)
        return 2
    print(f"结束 {report['status']} 完成 {len(results)} 失败 {len(results)-passed} "
          f"耗时 {report['duration_ms']}ms {report.get('reason', '')} 报告 {path.relative_to(root)}", flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
