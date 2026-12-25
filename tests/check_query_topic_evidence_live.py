"""真实 localhost HTTP 回归：本地引用、跨品牌追问和明确型号；仅清理自己的会话。"""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
import sys
import time
import traceback
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kb.history import MongoHistoryStore
from workflow_logging import configure_logging, logger

BASE_URL = "http://127.0.0.1:8000"
SOURCE_QUERY_ID = "89ddd1a5-2a45-45e0-a75f-60b37479f35d"
CLARIFICATION_NODES = {"node_item_name_confirm", "node_answer_output"}
KNOWN_STATUSES = {"completed", "needs_clarification", "failed", "stub", "accepted"}


def safe_error(error: BaseException) -> dict:
    """异常只保留类型和代码位置，不输出消息、响应或请求 URL。"""
    return {"error_type": type(error).__name__, "error_locations": [
        f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
        for frame in traceback.extract_tb(error.__traceback__)]}


async def wait_with_progress(awaitable, stage: str):
    """异步后台执行；未完成时每 30 秒输出一次无正文的等待状态。"""
    started = time.monotonic()
    task = asyncio.create_task(awaitable)
    logger.info("[topic_live] 开始 | 阶段=%s", stage)
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=30)
            if not done:
                logger.info("[topic_live] 等待中 | 阶段=%s | 耗时=%.1fs", stage, time.monotonic() - started)
        value = await task
        logger.info("[topic_live] 阶段完成 | 阶段=%s | 耗时=%.1fs", stage, time.monotonic() - started)
        return value
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def read_source_record(store: MongoHistoryStore) -> dict:
    """只读指定旧轮次，不把用户旧问题或旧会话写入输出。"""
    row = await store._run_blocking(lambda: store._get_collection().find_one(
        {"query_id": SOURCE_QUERY_ID, "role": "user"},
        {"_id": 0, "text": 1, "content": 1, "rewritten_query": 1,
         "item_names": 1, "ts": 1, "session_id": 1}))
    if not isinstance(row, dict):
        raise AssertionError()
    return row


def fingerprint(record: dict) -> str:
    return sha256(json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


async def run_case(client: httpx.AsyncClient, store: MongoHistoryStore,
                   case: str, session_id: str, query: str, *, clarification: bool = False) -> dict:
    """完成一次真实非流式请求，逐项记录判断；任何失败都返回脱敏结果。"""
    started = time.monotonic()
    result = {"case": case, "status": "running", "checks": {}, "counts": {}}
    checks = result["checks"]
    try:
        response = await wait_with_progress(client.post("/query", json={
            "query": query, "session_id": session_id, "is_stream": False}), case)
        result["http_status"] = response.status_code
        checks["http_200"] = response.status_code == 200
        payload = response.json()
        if not isinstance(payload, dict):
            raise AssertionError()
        status = payload.get("status")
        result["response_status"] = status if status in KNOWN_STATUSES else "unexpected"
        answer, citations = payload.get("answer"), payload.get("citations")
        nodes, images = payload.get("done_list"), payload.get("image_urls", [])
        checks.update(
            live_mode=payload.get("mode") == "live",
            session_matches=payload.get("session_id") == session_id,
            history_persisted=payload.get("history_persisted") is True,
            answer_nonempty=isinstance(answer, str) and bool(answer.strip()),
            citation_list=isinstance(citations, list), node_list=isinstance(nodes, list),
            no_running_nodes=payload.get("running_list") == [],
            expected_status=status == ("needs_clarification" if clarification else "completed"),
        )
        answer = answer if isinstance(answer, str) else ""
        citations = citations if isinstance(citations, list) else []
        nodes = nodes if isinstance(nodes, list) else []
        local = [row for row in citations if isinstance(row, dict) and row.get("source_type") == "milvus"]
        matched = [row for row in local if "B3-241H" in str(row.get("file_title", ""))]
        result["counts"].update(answer_chars=len(answer), citations=len(citations),
            local_citations=len(local), target_local_citations=len(matched),
            completed_nodes=len(nodes), images=len(images) if isinstance(images, list) else 0)
        if clarification:
            checks.update(
                answer_mentions_xiaomi="小米" in answer,
                answer_excludes_huawei="华为" not in answer and "mateview" not in answer.lower(),
                answer_requests_category=any(word in answer for word in (
                    "品类", "类别", "哪一类", "哪类", "哪种", "类型", "产品系列", "具体产品",
                    "手机", "电视", "路由器", "空调")),
                no_citations=not citations,
                only_intent_and_output=len(nodes) == 2 and set(nodes) == CLARIFICATION_NODES,
            )
            query_id = payload.get("query_id")
            checks["query_id_present"] = isinstance(query_id, str) and bool(query_id)
            records = await wait_with_progress(store.load_history(session_id, limit=20), case + "_mongo")
            turn = [row for row in records if row.get("query_id") == query_id] if checks["query_id_present"] else []
            users = [row for row in turn if row.get("role") == "user"]
            assistants = [row for row in turn if row.get("role") == "assistant"]
            checks.update(
                mongo_one_user=len(users) == 1, mongo_one_assistant=len(assistants) == 1,
                mongo_rewritten_keeps_xiaomi=bool(turn) and all(
                    isinstance(row.get("rewritten_query"), str) and "小米" in row["rewritten_query"]
                    and "华为" not in row["rewritten_query"] and "mateview" not in row["rewritten_query"].lower()
                    for row in turn),
                mongo_answer_matches=len(assistants) == 1 and assistants[0].get("text") == answer,
            )
            result["counts"]["mongo_turn_records"] = len(turn)
        else:
            checks["has_target_local_citation"] = bool(matched)
            result["local_evidence_ids"] = [row.get("evidence_id", "") for row in local]
            result["answer_scope"] = {"mentions_target_model": "B3-241H" in answer,
                                      "mentions_local_basis": any(word in answer for word in ("知识库", "手册", "本地资料")),
                                      "mentions_freesync": "freesync" in answer.lower()}
            # 模型可能合并引用为[1,2]或[1、2]；检查编号，不依赖逐个括号的排版。
            numbers = {int(number) for group in re.findall(
                r"[\[【](\d+(?:\s*[,，、]\s*\d+)*)[\]】]", answer)
                for number in re.findall(r"\d+", group)}
            result["inline_reference_numbers"] = sorted(numbers)
            checks["references_in_range"] = all(1 <= number <= len(citations) for number in numbers)
            checks["answer_uses_local_reference"] = any(
                row in matched and index in numbers
                for index, row in enumerate(citations, 1))
        if not all(checks.values()):
            raise AssertionError()
        result["status"] = "passed"
    except Exception as error:
        result.update(status="failed", **safe_error(error))
        logger.error("[topic_live] 场景失败 | 场景=%s | 类型=%s | 位置=%s", case,
                     result["error_type"], " -> ".join(result["error_locations"]))
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    logger.info("[topic_live] 场景结束 | 场景=%s | 状态=%s | 检查=%d | 未通过=%d | 引用=%d | 耗时=%.1fs",
                case, result["status"], len(checks), sum(not value for value in checks.values()),
                result["counts"].get("citations", 0), result["elapsed_seconds"])
    return result


async def clean_owned_session(client: httpx.AsyncClient, store: MongoHistoryStore,
                              session_id: str, owned: set[str], timeout_seconds: float) -> dict:
    """仅删本次 UUID 会话；服务仍运行任务时等待，避免 Mongo 删除后又被后台写回。"""
    if session_id not in owned or not session_id.startswith("topic-evidence-live-"):
        raise AssertionError()
    deadline = time.monotonic() + timeout_seconds
    while True:
        response = await client.delete("/history/" + session_id, timeout=15)
        if response.status_code != 409:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError()
        await asyncio.sleep(5)
    if response.status_code != 200:
        raise AssertionError()
    payload = response.json()
    if (not isinstance(payload, dict) or payload.get("session_id") != session_id
            or type(payload.get("deleted_count")) is not int):
        raise AssertionError()
    remaining = await store.load_history(session_id, limit=1)
    if remaining:
        raise AssertionError()
    return {"status": "passed", "deleted_count": payload["deleted_count"], "empty_verified": True}


async def main(timeout_seconds: float) -> int:
    run_id = uuid4().hex
    output_dir = ROOT / "outputs/query_topic_evidence_live" / run_id
    log_file = configure_logging(output_dir)
    for name in ("httpx", "httpcore", "pymongo"):
        logging.getLogger(name).setLevel(logging.ERROR)
    destination = output_dir / "report.json"
    sessions = ["topic-evidence-live-" + run_id + "-topic", "topic-evidence-live-" + run_id + "-model"]
    owned: set[str] = set()
    report = {"run_id": run_id, "status": "running", "cases": [], "checks": {}, "cleanup": [],
              "session_ids": sessions, "log_file": str(log_file.relative_to(ROOT))}
    store = MongoHistoryStore(timeout_ms=6000)
    source_before = None
    started = time.monotonic()
    exit_code = 1
    timeout = httpx.Timeout(timeout_seconds, connect=10, write=10, pool=10)
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=timeout, trust_env=False, follow_redirects=False) as client:
        try:
            if not store.configured:
                raise AssertionError()
            health = await wait_with_progress(client.get("/health", timeout=10), "health")
            if health.status_code != 200 or health.json() != {"ok": True}:
                raise AssertionError()
            source = await wait_with_progress(read_source_record(store), "source_read")
            source_before = fingerprint(source)
            if source.get("session_id") in sessions:
                raise AssertionError()
            original = source.get("text", source.get("content", ""))
            if not isinstance(original, str) or not original.strip():
                raise AssertionError()
            # 随机测试会话必须为空；这里只做查询，不清空任何可能已有的记录。
            for sid in sessions:
                if await store.load_history(sid, limit=1):
                    raise AssertionError()
                owned.add(sid)
            first = await run_case(client, store, "historical_huawei_local", sessions[0], original)
            report["cases"].append(first)
            # 收到HTTP终态后才做同会话下一轮；传输失败时保留明确的跳过状态。
            if first.get("response_status") in {"completed", "needs_clarification", "failed", "stub"}:
                report["cases"].append(await run_case(client, store, "xiaomi_topic_switch", sessions[0],
                    "小米的型号有哪些", clarification=True))
            else:
                report["cases"].append({"case": "xiaomi_topic_switch", "status": "skipped",
                    "checks": {"previous_request_finished": False}, "counts": {}})
            report["cases"].append(await run_case(client, store, "explicit_huawei_model", sessions[1],
                "华为显示器 B3-241H 如何安装底座？"))
            report["checks"]["all_cases_passed"] = len(report["cases"]) == 3 and all(
                case["status"] == "passed" for case in report["cases"])
        except Exception as error:
            report.update(**safe_error(error))
            logger.error("[topic_live] 执行失败 | 类型=%s | 位置=%s", type(error).__name__,
                         " -> ".join(report["error_locations"]))
        finally:
            for index, sid in enumerate(sessions):
                if sid not in owned:
                    report["cleanup"].append({"session_index": index, "status": "skipped",
                                              "owned_session_verified": False})
                    continue
                try:
                    cleaned = await wait_with_progress(clean_owned_session(client, store, sid, owned,
                        timeout_seconds), f"cleanup_{index + 1}")
                    report["cleanup"].append({"session_index": index, **cleaned})
                except Exception as error:
                    failure = safe_error(error)
                    report["cleanup"].append({"session_index": index, "status": "failed", **failure})
                    logger.error("[topic_live] 清理失败 | 序号=%d | 类型=%s | 位置=%s", index,
                                 failure["error_type"], " -> ".join(failure["error_locations"]))
            report["checks"]["owned_sessions_cleaned"] = len(report["cleanup"]) == 2 and all(
                row["status"] == "passed" for row in report["cleanup"])
            try:
                source_after = await wait_with_progress(read_source_record(store), "source_verify")
                report["checks"]["source_record_unchanged"] = source_before is not None and fingerprint(source_after) == source_before
            except Exception as error:
                report["checks"]["source_record_unchanged"] = False
                report["source_verify_error"] = safe_error(error)
            try:
                await store.close()
            except Exception as error:
                report["store_close_error"] = safe_error(error)
            passed = bool(report["checks"].get("all_cases_passed")) and all(report["checks"].values())
            passed = passed and "error_type" not in report and "store_close_error" not in report
            report.update(status="passed" if passed else "failed", elapsed_seconds=round(time.monotonic() - started, 3))
            destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            logger.info("[topic_live] 验收结束 | 状态=%s | 场景数=%d | 耗时=%.1fs | 报告=%s",
                        report["status"], len(report["cases"]), report["elapsed_seconds"], destination)
            print(json.dumps({"status": report["status"], "case_count": len(report["cases"]),
                              "report": str(destination)}, ensure_ascii=True))
            exit_code = 0 if passed else 1
    return exit_code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只访问本地8000端口的真实非流式查询回归")
    parser.add_argument("--timeout-seconds", type=int, default=600, choices=range(30, 1801), metavar="30..1800")
    args = parser.parse_args()
    try:
        raise SystemExit(asyncio.run(main(args.timeout_seconds)))
    except Exception as error:
        print(json.dumps({"status": "failed", **safe_error(error)}, ensure_ascii=True))
        raise SystemExit(1) from None
