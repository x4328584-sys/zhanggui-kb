"""真实HTTP/SSE验收：三类问题，模型/Milvus/Mongo均真实；只清理独立测试会话。"""
import asyncio
import argparse
from datetime import datetime
import json
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    ("parallel", "华为显示器 B3-241H 有哪些接口，以及如何安装底座？请依据已导入的用户指南分别回答。"),
    ("sequential", "华为显示器 B3-241H：先查明它有哪些显示接口，再根据查到的接口判断连接电脑需要准备哪些线缆。只依据已导入的用户指南，资料未说明的部分请明确说不知道。"),
    ("single", "华为显示器 B3-241H 如何安装底座？"),
]


async def run_case(client, name, question, sid, owned):
    started = time.monotonic()
    existing = await client.get(f"/history/{sid}")
    existing.raise_for_status()
    if existing.json().get("items"):
        raise ValueError("测试会话不为空")
    owned.add(sid)
    submitted = await client.post("/query", json={"query": question, "session_id": sid, "is_stream": True})
    submitted.raise_for_status()
    ack = submitted.json()
    events, current, content = [], "", []
    async with client.stream("GET", f"/stream/{sid}", params={"query_id": ack["query_id"]}) as response:
        response.raise_for_status()
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                current = line[6:].strip()
            elif line.startswith("data:"):
                content.append(line[5:].strip())
            elif not line and content:
                value = json.loads("\n".join(content))
                events.append((current, value))
                content = []
    finals = [value for kind, value in events if kind == "final"]
    final = finals[-1] if finals else {}
    answer, citations, nodes = final.get("answer", ""), final.get("citations", []), final.get("done_list", [])
    delta = "".join(value.get("text", "") for kind, value in events if kind == "delta")
    progress = [value for kind, value in events if kind == "progress"]
    subprogress = [value for value in progress if value.get("subquery_id")]
    refs = [int(value) for value in re.findall(r"\[(\d+)\]", answer)]
    history = await client.get(f"/history/{sid}")
    history.raise_for_status()
    records = history.json().get("items", [])
    checks = {
        "completed": final.get("status") == "completed", "one_final": len(finals) == 1,
        "live_mode": final.get("mode") == "live", "nonempty_answer": bool(answer.strip()),
        "delta_matches_final": bool(delta) and delta == answer,
        "local_citations": any(row.get("source_type") == "milvus" for row in citations),
        "inline_citations_valid": bool(refs) and all(1 <= number <= len(citations) for number in refs),
        "one_user_one_assistant": len(records) == 2 and sorted(row.get("role") for row in records) == ["assistant", "user"],
        "original_user_question_preserved": any(row.get("role") == "user" and row.get("text") == question for row in records),
        "stored_answer_matches": any(row.get("role") == "assistant" and row.get("text") == answer for row in records),
    }
    if name == "single":
        checks.update(no_planner="node_query_plan" not in nodes, no_subtasks=not subprogress, original_route=len(nodes) == 8)
    else:
        checks.update(planner_ran="node_query_plan" in nodes, executor_ran="node_execute_query_plan" in nodes,
            four_parent_nodes=len(nodes) == 4, subtask_progress=bool(subprogress),
            parent_not_prematurely_done=all("node_execute_query_plan" not in value.get("done_list", []) for value in subprogress))
        if name == "sequential":
            checks["dependency_round_completed"] = any(value.get("round") == 2 and value.get("status") == "completed" for value in subprogress)
    result = {"case": name, "status": "passed" if all(checks.values()) else "failed", "checks": checks,
              "elapsed_seconds": round(time.monotonic() - started, 2), "answer_chars": len(answer),
              "citation_count": len(citations), "delta_events": sum(kind == "delta" for kind, _ in events),
              "parent_nodes": nodes, "subquery_count": len({value["subquery_id"] for value in subprogress}),
              "rounds": sorted({value["round"] for value in subprogress}),
              "subquery_terminal_statuses": {value["subquery_id"]: value["status"] for value in subprogress if value.get("stage") == "complete"}}
    return result


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=[name for name, _ in CASES])
    args = parser.parse_args()
    directory = ROOT / "outputs/multiquery_live" / (datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8])
    directory.mkdir(parents=True)
    report = {"cases": [], "cleanup": []}
    owned = set()
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=180, trust_env=False) as client:
        for name, question in CASES:
            if args.case and args.case != name:
                continue
            sid = "multiquery-live-" + uuid4().hex
            print("START:", name, flush=True)
            worker = asyncio.create_task(run_case(client, name, question, sid, owned))
            try:
                while not worker.done():
                    done, _ = await asyncio.wait({worker}, timeout=15)
                    if not done:
                        print("WAIT:", name, flush=True)
                result = await worker
            except Exception as error:
                result = {"case": name, "status": "failed", "error_type": type(error).__name__}
            report["cases"].append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if sid not in owned:
                report["cleanup"].append({"case": name, "ok": False, "reason": "OWNERSHIP_NOT_VERIFIED"})
                continue
            for attempt in range(24):
                response = await client.delete(f"/history/{sid}")
                if response.status_code != 409:
                    break
                await asyncio.sleep(5)
            cleanup = {"case": name, "ok": response.status_code == 200,
                       "deleted_count": response.json().get("deleted_count") if response.status_code == 200 else None}
            if cleanup["ok"]:
                check = await client.get(f"/history/{sid}")
                cleanup["empty_verified"] = check.status_code == 200 and check.json().get("items") == []
            report["cleanup"].append(cleanup)
            (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["status"] = "passed" if all(row["status"] == "passed" for row in report["cases"]) and all(
        row["ok"] and row.get("empty_verified") for row in report["cleanup"]) else "failed"
    (directory / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("REPORT:", directory / "report.json", flush=True)
    return report["status"] == "passed"


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(main()) else 1)
