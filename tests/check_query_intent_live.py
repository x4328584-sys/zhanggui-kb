"""真实查询主图验收：追问→补型号→真实多路检索/重排/答案，隔离测试会话。"""

import asyncio
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.query_process.api.query_service import QueryRequest, QueryService
from app.query_process.agent.nodes.node_search_embedding import load_search_settings
from kb.history import MongoHistoryStore
from kb.milvus_client import _sdk_operation, milvus_client
from kb.milvus_versions import VersionRegistry
from workflow_logging import configure_logging, logger, log_async_step


def select_existing_item():
    settings = load_search_settings()
    client = milvus_client.get_client(settings)
    registry = VersionRegistry(settings)
    registry.bootstrap(client)
    with registry.search_filter() as expression, _sdk_operation("intent_live_existing_item"):
        rows = client.query(settings.milvus_chunk_collection, filter=expression,
            output_fields=["item_name"], limit=10, consistency_level="Strong", timeout=10)
    names = list(dict.fromkeys(row["item_name"] for row in rows))
    if not names:
        raise ValueError("真实全链路验收需要已有生效切片")
    return next((name for name in names if "迅饶" in name), names[0])


async def collect_events(service, accepted):
    result = []
    subscription = service.subscribe(accepted["session_id"], accepted["query_id"])
    try:
        async for frame in subscription:
            event, data = "", None
            for line in frame.splitlines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    data = json.loads(line[6:])
            if data is not None:
                result.append((event, data))
    finally:
        await subscription.aclose()
    return result


@log_async_step
async def main(log_file):
    sid = "intent-live-" + uuid4().hex
    report = {"status": "pending", "session_id": sid, "turns": [], "log_file": str(log_file.relative_to(ROOT))}
    store, service = MongoHistoryStore(timeout_ms=5000), None
    try:
        assert store.configured
        assert await store.load_history(sid) == []
        name = await asyncio.to_thread(select_existing_item)
        service = QueryService(history_store=store, execution_mode="live", timeout_seconds=240)
        for case, query, stream in (
            ("missing_product", "这个设备如何完成通讯配置？", False),
            ("supply_product", name, True),
        ):
            accepted = await service.submit(QueryRequest(query=query, session_id=sid, is_stream=stream))
            final = await service.wait_result(sid, accepted["query_id"])
            assert final["mode"] == "live"
            assert final["status"] == ("needs_clarification" if case == "missing_product" else "completed")
            assert final["answer"].strip() and final["history_persisted"]
            expected = {"node_item_name_confirm", "node_answer_output"}
            if case == "supply_product":
                expected |= {"node_search_embedding", "node_search_embedding_hyde", "node_web_search_mcp",
                             "node_query_kg", "node_rrf", "node_rerank"}
                assert any(citation.get("source_type") == "milvus" for citation in final["citations"])
            assert set(final["done_list"]) == expected
            events = await collect_events(service, accepted)
            deltas = [data["text"] for event, data in events if event == "delta"]
            assert "".join(deltas) == (final["answer"] if stream else "")
            assert sum(event == "final" for event, _ in events) == 1
            snapshot = await store.load_dialogue_state(sid)
            assert snapshot["last_task_id"] == accepted["query_id"]
            if case == "missing_product":
                assert snapshot["pending"] and snapshot["pending"]["requested_slot"] == "item_names"
            else:
                assert snapshot["pending"] is None and snapshot["confirmed_entities"]
                assert [entity["name"] for entity in snapshot["confirmed_entities"]] == [name]
            records = await store.load_history(sid)
            assistants = [row for row in records if row["role"] == "assistant" and row["query_id"] == accepted["query_id"]]
            assert len(assistants) == 1 and assistants[0]["text"] == final["answer"]
            report["turns"].append({"case": case, "stream": stream, "status": final["status"],
                "nodes": final["done_list"], "delta_count": len(deltas), "answer_chars": len(final["answer"]),
                "citation_count": len(final["citations"]), "image_count": len(final["image_urls"]),
                "snapshot_revision": snapshot["revision"]})
            logger.info("[query_intent_live] 回合通过 | 场景=%s | 节点数=%d | 引用数=%d | delta=%d",
                        case, len(expected), len(final["citations"]), len(deltas))
        report["status"] = "passed"
    except Exception as error:
        report.update(status="failed", error_type=type(error).__name__)
        raise
    finally:
        try:
            report["cleanup_deleted"] = await store.clear_session(sid)
        finally:
            if service is not None:
                await service.close()
            else:
                await store.close()
            await asyncio.to_thread(milvus_client.close)
            destination = log_file.parent.parent / f"{log_file.stem}_result.json"
            destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            logger.info("[query_intent_live] 验收结束 | 状态=%s | 报告=%s", report["status"], destination)
            print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    logfile = configure_logging(ROOT / "outputs/query_intent_live")
    try:
        asyncio.run(main(logfile))
    except Exception as error:
        print(f"FAIL: {type(error).__name__}（代码位置见脱敏日志）")
        raise SystemExit(1) from None
