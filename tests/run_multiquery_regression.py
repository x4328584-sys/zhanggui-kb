"""汇总本次改动相关离线检查；逐脚本保留退出码，不把日志量当测试数量。"""
from datetime import datetime
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = [
    "check_query_plan.py", "check_multiquery_execution.py", "check_multiquery_answer.py",
    "check_query_registration.py", "check_query_graph.py", "check_query_runner.py",
    "check_query_web_service.py", "check_query_api_core.py", "check_query_sse_transport.py",
    "check_intent_topic_consistency.py", "check_intent_tools.py", "check_intent_flow.py",
    "check_dialogue_persistence.py", "check_rerank.py", "check_answer_output.py",
    "check_answer_transport.py", "check_retrieval_state.py", "check_retrieval_flow_state.py",
    "check_search_embedding.py", "check_search_embedding_hyde.py", "check_image_url_refresh.py",
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--retry-report", type=Path)
    args = parser.parse_args()
    output = ROOT / "outputs/multiquery_regression" / datetime.now().strftime("%Y%m%d_%H%M%S")
    output.mkdir(parents=True)
    previous = json.loads(args.retry_report.read_text(encoding="utf-8")) if args.retry_report else None
    old_rows = {row["script"]: row for row in previous["scripts"]} if previous else {}
    scripts = [script for script in SCRIPTS if not previous or old_rows[script]["exit_code"] != 0]
    new_rows = {}
    for script in scripts:
        result = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tests" / script)],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        text = result.stdout + "\n" + result.stderr
        (output / (script + ".log")).write_text(text, encoding="utf-8")
        matches = re.findall(r"(?:PASS groups:\s*|Ran\s+)(\d+)", text)
        new_rows[script] = {"script": script, "exit_code": result.returncode,
                           "reported_checks_or_groups": int(matches[-1]) if matches else None}
        print(json.dumps(new_rows[script], ensure_ascii=False), flush=True)
    rows = [new_rows.get(script, old_rows.get(script)) for script in SCRIPTS]
    report = {"status": "passed" if all(row["exit_code"] == 0 for row in rows) else "failed", "scripts": rows}
    if args.retry_report:
        report.update(previous_report=str(args.retry_report), rechecked_scripts=scripts)
    (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("REPORT:", output / "report.json")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
