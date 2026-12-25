"""主图到 Web 事件转换：真实节点进度、前置澄清和模型增量白名单。"""

import asyncio
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.web.query_runner import NODE_LABELS, BASE_NODES, run_query_graph, build_query_final
from kb.query_process.registry import get_query_node_registry

check = TestCase()


async def main():
    events = []

    async def emit(name, data):
        events.append((name, data))

    state = {"original_question": "PRIVATE_QUESTION", "query_execution_mode": "stub"}
    before = deepcopy(state)
    with check.assertLogs("zhanggui", level="INFO") as logs:
        result = await run_query_graph(state, emit, stream=True)
    check.assertEqual(state, before)
    check.assertEqual(result["status"], "stub")
    check.assertEqual(result["answer"], "")
    check.assertEqual(len(events), 16)
    for node in BASE_NODES:
        check.assertEqual([data["status"] for name, data in events if data["node"] == node], ["running", "done"])
    check.assertEqual(events[-1][1]["percent"], 100)
    check.assertEqual(events[-1][1]["done_list"], [name for name in NODE_LABELS if name in BASE_NODES])
    check.assertEqual(events[-1][1]["running_list"], [])
    check.assertEqual(result["done_list"], [name for name in NODE_LABELS if name in BASE_NODES])
    check.assertEqual(result["_history"], {"rewritten_query":"PRIVATE_QUESTION", "item_names":[]})
    check.assertNotIn("PRIVATE_", "\n".join(logs.output))
    print("PASS: 真实主图16个进度事件、完成数量、骨架标记、无伪增量及日志脱敏")

    def clarify(current):
        return {"intent_status": "needs_clarification", "clarification_question": "请确认产品型号",
                "query_node_trace": ["node_item_name_confirm"]}

    registry = get_query_node_registry()
    registry["node_item_name_confirm"] = clarify
    events.clear()
    with patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
        result = await run_query_graph(state, emit, stream=True)
    check.assertEqual(result["status"], "needs_clarification")
    check.assertEqual(result["answer"], "请确认产品型号")
    check.assertEqual(sum(data["status"] == "skipped" for _, data in events), 6)
    check.assertEqual(events[-1][1]["total"], 2)
    check.assertEqual(events[-1][1]["percent"], 100)
    print("PASS: 澄清直出、6个未执行节点标跳过、总数动态调整")

    class TokenGraph:
        async def astream_events(self, *args, **kwargs):
            yield {"event": "on_chat_model_stream", "name": "llm", "metadata": {"langgraph_node": "node_item_name_confirm"},
                   "data": {"chunk": SimpleNamespace(content="PRIVATE_INTERMEDIATE")}}
            yield {"event": "on_chat_model_stream", "name": "llm", "metadata": {"langgraph_node": "node_answer_output"},
                   "data": {"chunk": SimpleNamespace(content=[{"type": "reasoning", "text": "PRIVATE_REASONING"},
                                                              {"type": "text", "text": "可见文本"}])}}
            yield {"event": "on_custom_event", "name": "answer_delta", "metadata": {"langgraph_node": "node_answer_output"},
                   "data": {"text": "增量"}}
            yield {"event": "on_chain_end", "name": "query_workflow", "parent_ids": [], "data": {"output": {
                "answer": "可见文本增量", "answer_status": "generated", "chunks": [{"content": "PRIVATE_CHUNK"}],
                "answer_citations": [{"evidence_id": "id-1", "file_title": "说明书", "source_type": "milvus",
                                      "metadata": {"secret": "PRIVATE_METADATA"}}]}}}

    for stream in (True, False):
        events.clear()
        with patch("kb.web.query_runner.build_query_graph", return_value=TokenGraph()):
            result = await run_query_graph(state, emit, stream=stream)
        check.assertEqual([data["text"] for name, data in events if name == "delta"], ["可见文本", "增量"] if stream else [])
        check.assertNotIn("PRIVATE_", str(events) + str(result))
        check.assertEqual(result["answer"], "可见文本增量")
        check.assertEqual(result["status"], "completed")
    with check.assertRaises(ValueError):
        build_query_final({"answer_status": "pending"})
    history_result = build_query_final({"answer_status":"generated", "answer":"test",
        "rewritten_question":"改写后的问题", "confirmed_entities":[
            {"name":"型号A", "entity_id":"1", "source":"user"},
            {"name":"型号A", "entity_id":"2", "source":"milvus"}]})
    check.assertEqual(history_result["_history"], {"rewritten_query":"改写后的问题", "item_names":["型号A"]})
    print("PASS: 答案增量筛选、非流式抑制增量、引用白名单、未完成状态拒绝")
    print("PASS groups: 3")


if __name__ == "__main__":
    asyncio.run(main())
