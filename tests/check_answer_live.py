"""真实答案API/Mongo验收：固定测试证据，SSE/非流式与同轮幂等保存。"""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langgraph.graph import StateGraph, START, END
from langgraph.runtime import Runtime
from app.query_process.agent.nodes.node_answer_output import node_answer_output
from app.query_process.api.query_service import QueryRequest, QueryService
from kb.history import MongoHistoryStore
from kb.query_process.context import QueryContext
from kb.web.query_runner import run_query_graph
from state import WorkflowState
from workflow_logging import configure_logging, logger, log_async_step


@log_async_step
async def main(log_file: Path):
    session_id = "answer-live-" + uuid4().hex
    store = MongoHistoryStore(timeout_ms=5000)
    service = None
    report = {"status": "pending", "session_id": session_id,
              "evidence_source": "fixed_synthetic_fixture", "external_model_calls": 2}
    image_url = "https://example.com/images/answer-test-panel.png"
    docs = [{"evidence_id": "answer-fixture:1", "chunk_id": 1, "doc_id": 1,
             "source_type": "milvus", "source": "local", "file_title": "测试网关配置说明",
             "title": "测试网关配置说明", "item_name": "测试网关",
             "text": "测试网关接入的三项配置步骤：1.连接局域网；2.在配置页面填写设备IP；3.选择MQTT协议并保存。"
                     + f"\n![配置示意图]({image_url})"}]
    builder = StateGraph(WorkflowState, context_schema=QueryContext)
    builder.add_node("node_answer_output", node_answer_output)
    builder.add_edge(START, "node_answer_output")
    builder.add_edge("node_answer_output", END)
    graph = builder.compile()

    async def runner(state, emit, *, stream):
        current = deepcopy(state)
        current.pop("query_execution_mode", None)
        current.update(rewritten_query=state["original_question"], item_names=["测试网关"],
                       reranked_docs=deepcopy(docs))
        with patch("kb.web.query_runner.build_query_graph", return_value=graph):
            return await run_query_graph(current, emit, stream=stream, history_store=store)

    try:
        assert store.configured
        assert await store.load_history(session_id) == []
        service = QueryService(runner=runner, history_store=store, timeout_seconds=90)
        turns = []
        for streaming in (True, False):
            accepted = await service.submit(QueryRequest(
                query="请根据资料列出测试网关接入的三项配置步骤。", session_id=session_id,
                is_stream=streaming))
            result = await service.wait_result(session_id, accepted["query_id"])
            assert result["status"] == "completed" and result["answer"].strip()
            assert result["image_urls"] == result["images"] == [image_url]
            assert result["history_persisted"] and result["history_assistant_saved"]
            records = await store.load_history(session_id)
            assistant = [row for row in records if row["query_id"] == accepted["query_id"]
                         and row["role"] == "assistant"]
            assert len(assistant) == 1
            assert assistant[0]["text"] == result["answer"]
            assert assistant[0]["image_urls"] == [image_url]
            assert assistant[0]["rewritten_query"] and assistant[0]["item_names"] == ["测试网关"]
            events = []
            subscription = service.subscribe(session_id, accepted["query_id"])
            try:
                async for frame in subscription:
                    event, payload = "", None
                    for line in frame.splitlines():
                        if line.startswith("event: "):
                            event = line[7:]
                        elif line.startswith("data: "):
                            payload = json.loads(line[6:])
                    if payload is not None:
                        events.append((event, payload))
            finally:
                await subscription.aclose()
            finals = [data for event, data in events if event == "final"]
            deltas = [data["text"] for event, data in events if event == "delta"]
            assert len(finals) == 1 and finals[0]["answer"] == result["answer"]
            assert "".join(deltas) == (result["answer"] if streaming else "")
            turns.append({"stream": streaming, "answer_chars": len(result["answer"]),
                          "delta_events": len(deltas), "final_events": len(finals),
                          "image_count": len(result["image_urls"]), "saved_assistant_count": 1})
            logger.info("[answer_live] 模式验证完成 | 流式=%s | delta=%d | final=1 | 图片=1 | 存档=通过",
                        streaming, len(deltas))
        records_before = await store.load_history(session_id)
        timeline = []

        async def emit_existing(event, payload):
            timeline.append(event)
            if event == "final":
                current = await store.load_history(session_id)
                saved = [row for row in current if row["query_id"] == accepted["query_id"]
                         and row["role"] == "assistant"]
                assert len(saved) == 1 and saved[0]["text"] == payload["answer"]

        initial = {"session_id": session_id, "task_id": accepted["query_id"],
                   "answer": result["answer"], "answer_status": "generated", "is_stream": True,
                   "rewritten_query": "请根据资料列出测试网关接入的三项配置步骤。",
                   "item_names": ["测试网关"], "image_urls": [image_url],
                   "answer_citations": result["citations"]}
        with patch("app.query_process.agent.nodes.node_answer_output.generate_answer",
                   side_effect=AssertionError("Existing answer must skip model")):
            duplicate = await node_answer_output(initial, Runtime(context=QueryContext(
                history_store=store, emit=emit_existing)))
        assert duplicate["history_assistant_saved"] and timeline[-1] == "final"
        records_after = await store.load_history(session_id)
        assert len(records_after) == len(records_before) == 4
        assert [row["ts"] for row in records_after] == [row["ts"] for row in records_before]
        report.update(status="passed", turns=turns, precomputed_skips_model=True,
                      idempotent_assistant_save=True, final_after_save=True,
                      stored_records_before_cleanup=4)
    finally:
        try:
            removed = await store.clear_session(session_id)
            report["cleanup_deleted"] = removed
            logger.info("[answer_live] 隔离会话清理完成 | 删除数=%d", removed)
        finally:
            if service is not None:
                await service.close()
            else:
                await store.close()
    destination = log_file.parent.parent / f"{log_file.stem}_result.json"
    report["log_file"] = str(log_file.relative_to(ROOT))
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[answer_live] PASS | 真实模型调用=2 | 流式/非流式=通过 | 重复存档=通过 | 报告=%s", destination)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    logfile = configure_logging(ROOT / "outputs/answer_live")
    try:
        asyncio.run(main(logfile))
    except Exception as error:
        print(f"FAIL: {type(error).__name__}（代码位置见安全日志）")
        raise SystemExit(1) from None
