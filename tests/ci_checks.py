"""GitHub Actions 与本地检查。发现违规退出 1，无法完成核验退出 2。"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import warnings

import ci_git
import ci_policy
import ci_static


def syntax(paths):
    failures = 0
    for path in paths:
        try:
            if path.is_symlink():
                raise OSError
            with warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter("always")
                compile(path.read_bytes(), str(path), "exec", dont_inherit=True)
            for warning in captured:
                print(f"{ci_policy.display(path.as_posix())} line {warning.lineno} ({warning.category.__name__})")
        except (SyntaxError, ValueError, OSError) as exc:
            failures += 1
            print(f"{ci_policy.display(path.as_posix())} line {getattr(exc, 'lineno', None)} ({type(exc).__name__})")
    print(f"Checked {len(paths)} Python files, {failures} failed")
    return int(failures > 0 or not paths)


def require(condition):
    if not condition:
        raise ValueError("invalid offline report")


def checked_report(root):
    """按同一清单重新计算范围和结果。仅返回可公开的固定字段。"""
    import run_offline_checks as gate

    selected, counts, scope = gate.select(root, [])
    path, = (root / "outputs/offline_checks").glob("*/report.json")
    require(path.resolve() == path and re.fullmatch(r"[0-9]{8}_[0-9]{6}_[0-9a-f]{8}", path.parent.name))
    data = json.loads(path.read_text(encoding="utf-8"))
    require(data["scope"] == scope == "all" and data["isolation"] == "python_guard")
    require(type(data["duration_ms"]) is int and data["duration_ms"] >= 0)
    clean = []
    for expected, row in zip(selected, data["scripts"], strict=True):
        require(row["script"] == expected["script"])
        require(type(row["exit_code"]) is int)
        require(type(row["guarded_processes"]) is int and row["guarded_processes"] > 0)
        require(type(row["duration_ms"]) is int and row["duration_ms"] >= 0)
        require(row["blocked_reason"] in (None, "timeout", *gate.BLOCKS))
        require(row["error_type"] is None or row["error_type"] in gate.ERRORS)
        location = row["failure_location"]
        require(location is None or re.fullmatch(r"\w+\.py:[1-9][0-9]{0,6}", location))
        ok = row["exit_code"] == 0 and row["blocked_reason"] is None
        require(row["status"] == ("passed" if ok else "failed"))
        require(not ok or (location is None and row["error_type"] is None))
        clean.append({k: row[k] for k in ("script", "status", "exit_code", "duration_ms",
                                          "guarded_processes", "error_type", "failure_location", "blocked_reason")})
    passed = sum(row["status"] == "passed" for row in clean)
    counts.update(executed=len(clean), passed=passed, failed=len(clean) - passed)
    code = int(counts["failed"] != 0)
    require(counts == data["counts"] and data["exit_code"] == code)
    require(data["status"] == ("failed" if code else "passed"))
    return dict(status=data["status"], scope=scope, isolation="python_guard", exit_code=code,
                counts=counts, duration_ms=data["duration_ms"], scripts=clean)


def publish(root, env):
    report = checked_report(root)
    counts = report["counts"]
    path = Path(tempfile.mkdtemp(prefix="offline-", dir=env["RUNNER_TEMP"])) / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
        print(f"### Offline gate\n\nApproved {counts['approved']} · Executed {counts['executed']} "
              f"· Passed {counts['passed']} · Failed {counts['failed']}", file=out)
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"report={path.as_posix()}", file=out)
    return report["exit_code"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("syntax", "report", "links"):
        commands.add_parser(name)
    for name in ("protected", "lint"):
        commands.add_parser(name).add_argument("--base")
    scan = commands.add_parser("secrets").add_mutually_exclusive_group()
    scan.add_argument("--staged", action="store_true")
    scan.add_argument("--base")
    commands.add_parser("deps").add_argument("--profile", choices=ci_static.LOCKS, default="cuda")
    args = parser.parse_args(argv)
    if args.command == "protected":
        return ci_policy.protected(ci_git.changed(ci_git.base_commit(args.base)))
    if args.command == "secrets":
        base = None
        if not args.staged and (args.base or os.getenv("GITHUB_ACTIONS")):
            base = ci_git.base_commit(args.base)
        return ci_policy.secrets(args.staged, base)
    if args.command == "lint":
        return ci_static.lint(ci_git.base_commit(args.base))
    if args.command == "links":
        return ci_static.links()
    if args.command == "deps":
        return ci_static.deps(args.profile)
    if args.command == "syntax":
        raw = subprocess.check_output(["git", "ls-files", "-z", "--", "*.py"])
        return syntax([Path(p.decode("utf-8")) for p in raw.split(b"\0") if p])
    if args.command == "report":
        return publish(Path.cwd().resolve(), os.environ)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        frame = exc.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        print(f"CI check failed ({type(exc).__name__}) at {Path(frame.tb_frame.f_code.co_filename).name}:{frame.tb_lineno}")
        sys.exit(2)
