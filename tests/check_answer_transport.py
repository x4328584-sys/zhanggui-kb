"""答案节点到Web/SSE/历史的离线集成；不调用模型或远程数据库。"""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from app.query_process.api.query_service import QueryRequest, QueryService
from check_history_tools import Collection
from kb.history import HistoryUnavailable, MongoHistoryStore
from kb.web.answer_payload import normalize_image_urls
from kb.web import query_runner as runner
from utils import mongo_history_utils as history

CHECK = TestCase()
SECRET = "PRIVATE_ANSWER_TRANSPORT"
IMAGE = "https://example.com/image.png?token=" + SECRET


def store():
    instance = MongoHistoryStore(uri="mongodb://unused.invalid", database="offline", collection="kb002")
    instance._collection = Collection()
    return instance


async def check_history_metadata():
    database = store()
    await database.append_user("session", "turn", SECRET + "_原问题")
    urls = [IMAGE, "/images/page.png", "javascript:alert(1)", IMAGE]
    citations = [{"evidence_id": "web:1", "file_title": "说明书", "source_type": "web"}]
    for _ in range(2):
        await history.save_chat_message("session", "assistant", SECRET + "_答案", "改写", ["产品"],
                                        query_id="turn", store=database, image_urls=urls, citations=citations)
    CHECK.assertEqual(len(database._collection.rows), 2)
    rows = await database.load_history("session")
    answer = next(row for row in rows if row["role"] == "assistant")
    CHECK.assertEqual(answer["image_urls"], [IMAGE, "/images/page.png"])
    CHECK.assertEqual(answer["images"], answer["image_urls"])
    CHECK.assertEqual(answer["citations"], citations)
    first_stamp = answer["ts"]
    writes = len(database._collection.writes)
    await database.complete_turn("session", "turn", {"rewritten_query": "最终改写", "item_names": ["产品"]},
                                 {"answer": SECRET + "_答案", "status": "completed",
                                  "image_urls": urls, "citations": citations, "history_assistant_saved": True})
    CHECK.assertEqual(len(database._collection.writes), writes + 1)
    rows = await database.load_history("session")
    answer = next(row for row in rows if row["role"] == "assistant")
    user = next(row for row in rows if row["role"] == "user")
    CHECK.assertEqual(answer["ts"], first_stamp)
    CHECK.assertEqual(user["text"], SECRET + "_原问题")
    CHECK.assertEqual(user["rewritten_query"], "最终改写")
    citations[0]["file_title"] = "changed"
    CHECK.assertEqual(answer["citations"][0]["file_title"], "说明书")
    await database.close()


async def check_owned_store_cleanup():
    for configured, failure in ((True, None), (False, None), (True, RuntimeError(SECRET)),
                                (True, asyncio.CancelledError())):
        fake = SimpleNamespace(configured=configured, save_answer=AsyncMock(return_value="id", side_effect=failure),
                               close=AsyncMock())
        with patch.object(history, "MongoHistoryStore", return_value=fake):
            if not configured:
                with CHECK.assertRaises(HistoryUnavailable):
                    await history.save_chat_message("s", "assistant", "answer", query_id="t")
                fake.save_answer.assert_not_awaited()
            elif failure is not None:
                with CHECK.assertRaises(type(failure)):
                    await history.save_chat_message("s", "assistant", "answer", query_id="t")
            else:
                CHECK.assertEqual(await history.save_chat_message("s", "assistant", "answer", query_id="t"), "id")
            fake.close.assert_awaited_once()


async def check_runner_bridge():
    class FakeGraph:
        async def astream_events(self, state, *, context, **kwargs):
            CHECK.assertTrue(context.defer_answer_persistence)
            CHECK.assertEqual(state["is_stream"], streaming)
            await context.emit("delta", {"text": "甲"})
            yield {"event": "on_chat_model_stream", "name": "model", "metadata": {"langgraph_node": "node_answer_output"},
                   "data": {"chunk": SimpleNamespace(content="甲")}}
            await context.emit("delta", {"text": "乙"})
            yield {"event": "on_custom_event", "name": "answer_delta", "metadata": {"langgraph_node": "node_answer_output"},
                   "data": {"text": "乙"}}
            await context.emit("final", {"answer": "early_should_not_win"})
            yield {"event": "on_chain_end", "name": "query_workflow", "parent_ids": [], "data": {"output": {
                "answer": "甲乙", "answer_status": "generated", "image_urls": [IMAGE, "/images/a.png"],
                "rewritten_query": "改写", "rewritten_question": "旧字段", "item_names": ["新商品"],
                "confirmed_entities": [{"name": "旧商品"}], "history_assistant_saved": False}}}

    original = {"original_question": SECRET, "is_stream": "untouched"}
    before = deepcopy(original)
    for streaming in (True, False):
        events = []

        async def emit(name, value):
            events.append((name, value))

        with patch.object(runner, "build_query_graph", return_value=FakeGraph()):
            final = await runner.run_query_graph(original, emit, stream=streaming)
        CHECK.assertEqual(original, before)
        CHECK.assertEqual("".join(value["text"] for name, value in events if name == "delta"),
                          "甲乙" if streaming else "")
        CHECK.assertFalse(any(name == "final" for name, _ in events))
        CHECK.assertEqual(final["answer"], "甲乙")
        CHECK.assertEqual(final["image_urls"], final["images"])
        CHECK.assertEqual(final["_history"], {"rewritten_query": "改写", "item_names": ["新商品"]})
        CHECK.assertFalse(final["history_assistant_saved"])


async def check_capacity_before_history_and_one_final():
    database = store()
    oversized = False

    async def custom_runner(state, emit, *, stream):
        await emit("final", {"status": "completed", "answer": "early_should_not_win"})
        await emit("delta", {"text": "可见增量"})
        return {"answer": "大" * 40000 if oversized else "完整答案", "status": "completed",
                "image_urls": [IMAGE, "/images/a.png"], "citations": [],
                "done_list": ["node_answer_output"], "_history": {"rewritten_query": "改写", "item_names": ["产品"]},
                "history_assistant_saved": False}

    service = QueryService(custom_runner, history_store=database, execution_mode='stub')
    with patch.object(database, "save_answer", wraps=database.save_answer) as save_answer:
        for oversized in (False, True):
            accepted = await service.submit(QueryRequest(query="原问题", is_stream=True))
            final = await service.wait_result(accepted["session_id"], accepted["query_id"])
            query = service._sessions[accepted["session_id"]].queries[accepted["query_id"]]
            CHECK.assertEqual(sum("event: final\n" in frame for _, frame in query.events), 1)
            if oversized:
                CHECK.assertEqual(final["status"], "failed")
                CHECK.assertEqual(final["error_code"], "EVENT_BUFFER_LIMIT")
                CHECK.assertFalse(final["history_assistant_saved"])
            else:
                CHECK.assertEqual(final["answer"], "完整答案")
                CHECK.assertTrue(final["history_assistant_saved"])
                CHECK.assertEqual(final["done_list"], ["node_answer_output"])
                CHECK.assertEqual(final["images"], [IMAGE, "/images/a.png"])
                rows = await database.load_history(accepted["session_id"])
                CHECK.assertEqual(len(rows), 2)
                CHECK.assertTrue(all(row["rewritten_query"] == "改写" for row in rows))
        CHECK.assertEqual(save_answer.await_count, 1)
    await service.close()


async def check_commit_gate_and_cancellation():
    database = store()
    entered, release = asyncio.Event(), asyncio.Event()
    original_save = database.save_answer

    async def gated_save(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original_save(*args, **kwargs)

    async def custom_runner(state, emit, *, stream):
        return {"status": "completed", "answer": "完成答案", "image_urls": [IMAGE], "citations": []}

    service = QueryService(custom_runner, history_store=database, execution_mode='stub')
    with patch.object(database, "save_answer", side_effect=gated_save):
        accepted = await service.submit(QueryRequest(query="问题", is_stream=True))
        await entered.wait()
        query = service._sessions[accepted["session_id"]].queries[accepted["query_id"]]
        CHECK.assertIsNone(query.final)
        CHECK.assertFalse(any("event: final\n" in frame for _, frame in query.events))
        closing = asyncio.create_task(service.close())
        await asyncio.sleep(0)
        CHECK.assertFalse(closing.done())
        release.set()
        await closing
        CHECK.assertEqual(query.final["status"], "completed")
        CHECK.assertTrue(query.final["history_assistant_saved"])
        CHECK.assertEqual(sum("event: final\n" in frame for _, frame in query.events), 1)
        CHECK.assertEqual(len(database._collection.rows), 2)


def check_images_and_ui_contract():
    urls = [IMAGE, {"url": "/images/a.png"}, "//evil.example/x", "javascript:alert(1)",
            "file:///tmp/a.png", "https://user:pass@example.com/x", "/\\evil", "/a\x00b", IMAGE]
    CHECK.assertEqual(normalize_image_urls(urls), [IMAGE, "/images/a.png"])
    html = (ROOT / "kb/web/query.html").read_text(encoding="utf-8")
    CHECK.assertIn("data.image_urls ?? data.images", html)
    CHECK.assertIn("record.image_urls ?? record.images", html)
    CHECK.assertIn("function safeImageUrl", html)
    CHECK.assertNotIn("innerHTML", html)
    CHECK.assertIn("view.answer.textContent", html)


async def main():
    groups = [("助手文本/图片/引用原子幂等upsert、旧字段兼容及重复存档保护", check_history_metadata),
              ("独立工具创建的Mongo客户端成功/失败/取消均关闭，未配置明确拒绝", check_owned_store_cleanup),
              ("运行上下文注入、双增量去重、非流式抑制与早期final拦截", check_runner_bridge),
              ("完整聚合覆盖早期final、容量预检先于存档、单final及图片一致", check_capacity_before_history_and_one_final),
              ("存档完成前不发final，取消等待写入完成后保留一致成功终态", check_commit_gate_and_cancellation)]
    with patch.object(socket, "create_connection", side_effect=AssertionError("No network")), \
         patch.object(socket.socket, "connect", side_effect=AssertionError("No network")):
        with CHECK.assertLogs("zhanggui", level="INFO") as logs:
            for title, function in groups:
                await function()
                print("PASS:", title)
            check_images_and_ui_contract()
        CHECK.assertNotIn(SECRET, "\n".join(logs.output))
    print("PASS: 图片安全边界、前端新旧字段兼容、纯文本渲染及日志脱敏")
    print("PASS groups:", len(groups) + 1)


if __name__ == "__main__":
    asyncio.run(main())
