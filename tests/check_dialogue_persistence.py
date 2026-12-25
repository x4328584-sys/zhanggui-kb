"""真实Mongo适配器的会话快照与API模式离线验证，不访问模型和远程服务。"""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from fastapi import HTTPException
from bson import ObjectId
from pydantic import ValidationError
from app.query_process.api.query_service import QueryRequest, QueryService
from app.query_process.dialogue.state import validate_dialogue_state
from check_history_tools import Collection
from kb.history import MongoHistoryStore
from kb.web.query_runner import build_query_final
from kb.web.dialogue_payload import normalize_dialogue_summary
from utils.mongo_history_utils import save_chat_message

CHECK = TestCase()
PRIVATE = "PRIVATE_DIALOGUE_TEST"


def snapshot(revision=1, task="turn"):
    data = validate_dialogue_state({})
    data.update(revision=revision, last_task_id=task)
    entity = {"entity_id": "test-id", "name": PRIVATE + "_网关", "source": "milvus"}
    data["confirmed_entities"] = [entity]
    data["pending"] = {"question": PRIVATE + "_怎么配置", "item_names": [],
                       "confirmed_entities": [], "candidates": [deepcopy(entity)],
                       "requested_slot": "item_names", "clarification_round": 1}
    return validate_dialogue_state(data)


def database(collection=None):
    target = MongoHistoryStore(uri="mongodb://offline.invalid", database="offline", collection="kb002")
    target._collection = collection if collection is not None else Collection()
    return target


async def finish(service, **request):
    accepted = await service.submit(QueryRequest(**request))
    final = await service.wait_result(accepted["session_id"], accepted["query_id"])
    return accepted, final


async def check_atomic_snapshot_upsert():
    store = database()
    tracker = snapshot()
    before = deepcopy(tracker)
    for _ in range(2):
        await save_chat_message("s", "assistant", PRIVATE + "_答案", query_id="turn", store=store,
                                image_urls=["/images/one.png"], citations=[], dialogue_state=tracker)
    CHECK.assertEqual(tracker, before)
    CHECK.assertEqual(len(store._collection.rows), 1)
    CHECK.assertEqual(len(store._collection.writes), 2)
    for identity, update, _ in store._collection.writes:
        CHECK.assertEqual(identity["query_id"], "turn")
        CHECK.assertEqual(update["$set"]["dialogue_state"], tracker)
        CHECK.assertEqual(update["$set"]["text"], PRIVATE + "_答案")
    loaded = await store.load_dialogue_state("s")
    CHECK.assertEqual(loaded, tracker)
    loaded["confirmed_entities"][0]["name"] = "changed"
    CHECK.assertEqual(await store.load_dialogue_state("s"), tracker)
    public = await store.load_history("s")
    CHECK.assertNotIn("dialogue_state", public[0])
    CHECK.assertNotIn("dialogue_state", (await store.load_messages("s"))[0].additional_kwargs)
    CHECK.assertEqual(await store.load_dialogue_state("other"), {})
    await store.close()


async def check_latest_only_and_failed_records():
    store = database()
    await store.save_answer("s", "one", "first", dialogue_state=snapshot())
    original = deepcopy(store._collection.rows[0])
    stamp = original["ts"]
    await store.append_user("s", "failed", "failed question")
    failed = {**deepcopy(original), "_id": ObjectId(), "query_id": "failed", "status": "failed",
              "ts": stamp + 1, "dialogue_state": snapshot(2, "failed")}
    store._collection.rows.append(failed)
    CHECK.assertEqual(await store.load_dialogue_state("s"), snapshot())
    legacy = {**deepcopy(original), "_id": ObjectId(), "query_id": "legacy", "ts": stamp + 2}
    legacy.pop("dialogue_state")
    legacy.pop("status")
    store._collection.rows.append(legacy)
    CHECK.assertEqual(await store.load_dialogue_state("s"), {})
    # 最新成功消息的非法快照不得静默回退到更早回合。
    legacy["dialogue_state"] = {"version": -1}
    with CHECK.assertRaises(ValueError):
        await store.load_dialogue_state("s")
    # 无 ts 的旧助手记录同样参与最新回合比较，而不是被现代记录覆盖。
    old_shape = {**deepcopy(original), "_id": ObjectId(), "query_id": "created-at-only",
                 "created_at": datetime.fromtimestamp((stamp + 1000) / 1000, tz=timezone.utc),
                 "dialogue_state": snapshot(3, "created-at-only")}
    old_shape.pop("ts")
    store._collection.rows.append(old_shape)
    CHECK.assertEqual(await store.load_dialogue_state("s"), old_shape["dialogue_state"])
    await store.close()


async def check_restart_failure_and_clear():
    backing, received = Collection(), []
    oversized = False
    should_fail = False

    async def fake_business(state, emit, *, stream):
        received.append(deepcopy(state))
        CHECK.assertEqual(state["query_execution_mode"], "live")
        if should_fail:
            raise RuntimeError(PRIVATE + "_failure")
        previous = state["dialogue_state"]
        next_state = snapshot(previous.get("revision", 0) + 1, state["task_id"])
        return {"status": "needs_clarification", "answer": "大" * 40000 if oversized else "请确认型号",
                "citations": [], "image_urls": [], "dialogue_state": {"must_not": "publish"},
                "dialogue_summary": {"intent": "product_query", "action": "ask",
                                     "requested_slot": "item_names", "clarification_round": 1,
                                     "private_candidates": PRIVATE},
                "_history": {"rewritten_query": "完整问题", "item_names": ["网关"], "dialogue_state": next_state}}

    first = QueryService(fake_business, history_store=database(backing), execution_mode="live")
    accepted, final = await finish(first, query="怎么配置", session_id="session", is_stream=True)
    CHECK.assertEqual(received[-1]["dialogue_state"], {})
    CHECK.assertEqual(final["mode"], "live")
    CHECK.assertEqual(final["status"], "needs_clarification")
    CHECK.assertTrue(final["history_assistant_saved"])
    CHECK.assertNotIn("dialogue_state", final)
    CHECK.assertNotIn("private_candidates", final["dialogue_summary"])
    saved = await first.history_store.load_dialogue_state("session")
    await first.close()

    second = QueryService(fake_business, history_store=database(backing), execution_mode="live")
    next_accepted, _ = await finish(second, query="就是这个", session_id="session")
    CHECK.assertEqual(received[-1]["dialogue_state"], saved)
    CHECK.assertNotEqual(accepted["query_id"], next_accepted["query_id"])
    CHECK.assertNotIn("answer", received[-1])
    CHECK.assertNotIn("retrieval_results", received[-1])
    successful = await second.history_store.load_dialogue_state("session")
    for oversized_value, failure_value in ((False, True), (True, False)):
        oversized, should_fail = oversized_value, failure_value
        _, failed = await finish(second, query="不应保存快照", session_id="session")
        CHECK.assertEqual(failed["status"], "failed")
        CHECK.assertEqual(await second.history_store.load_dialogue_state("session"), successful)
    oversized, should_fail = False, False
    cleared = await second.clear_history("session")
    CHECK.assertGreater(cleared["deleted_count"], 0)
    CHECK.assertEqual(await second.history_store.load_dialogue_state("session"), {})
    await finish(second, query="重新提问", session_id="session")
    CHECK.assertEqual(received[-1]["dialogue_state"], {})
    await second.close()


async def check_mode_and_server_owned_state():
    empty = SimpleNamespace(configured=False, close=AsyncMock())
    with patch.dict(os.environ, {}, clear=True):
        service = QueryService(history_store=empty)
        CHECK.assertEqual(service.execution_mode, "live")
        with CHECK.assertRaises(HTTPException) as error:
            await service.submit(QueryRequest(query="问题"))
        CHECK.assertEqual(error.exception.status_code, 503)
        CHECK.assertEqual(service._sessions, {})
        await service.close()
    with patch.dict(os.environ, {"QUERY_EXECUTION_MODE": "stub"}, clear=True):
        service = QueryService(history_store=empty)
        CHECK.assertEqual(service.execution_mode, "stub")
        accepted, final = await finish(service, query="仅离线骨架")
        CHECK.assertEqual((accepted["mode"], final["mode"], final["status"]), ("stub", "stub", "stub"))
        await service.close()
    for bad in ("bad", "", 1):
        with CHECK.assertRaises(ValueError):
            QueryService(history_store=empty, execution_mode=bad)
    for extra in ({"dialogue_state": {}}, {"execution_mode": "stub"}, {"query_execution_mode": "stub"}):
        with CHECK.assertRaises(ValidationError):
            QueryRequest(query="问题", **extra)


async def check_snapshot_load_failure_before_append():
    target = database()
    await target.save_answer("session", "old", "old", dialogue_state=snapshot())
    target._collection.rows[0]["dialogue_state"] = {"version": -100}
    writes = len(target._collection.writes)
    service = QueryService(history_store=target, execution_mode="live")
    with CHECK.assertRaises(HTTPException) as error:
        await service.submit(QueryRequest(query="新问题", session_id="session"))
    CHECK.assertEqual(error.exception.status_code, 503)
    CHECK.assertEqual(len(target._collection.writes), writes)
    CHECK.assertEqual(service._reservations, set())
    CHECK.assertEqual(service._tasks, set())
    await service.close()


async def check_final_private_state_and_direct_node():
    from importlib import import_module
    from langgraph.runtime import Runtime
    from kb.query_process.context import QueryContext
    node = import_module("app.query_process.agent.nodes.node_answer_output")
    tracker = snapshot()
    initial = {"session_id": "direct", "task_id": "turn", "original_question": "问题", "answer": "现成答案",
               "answer_status": "generated", "dialogue_state": tracker,
               "dialogue_summary": {"intent": "knowledge_query", "action": "answer",
                                    "requested_slot": "", "clarification_round": 0,
                                    "extra": PRIVATE}}
    public = build_query_final(initial)
    CHECK.assertEqual(public["_history"]["dialogue_state"], tracker)
    CHECK.assertNotIn("dialogue_state", {key: value for key, value in public.items() if key != "_history"})
    CHECK.assertNotIn("extra", public["dialogue_summary"])
    CHECK.assertEqual(set(public["dialogue_summary"]),
                      {"intent", "action", "requested_slot", "clarification_round"})
    for invalid in ([], {"intent": 1}, {"action": "bad\n"},
                    {"clarification_round": True}, {"clarification_round": 4}):
        with CHECK.assertRaises(ValueError):
            normalize_dialogue_summary(invalid)
    CHECK.assertEqual(normalize_dialogue_summary({"flow_id": "old", "stack_depth": 10}),
                      {"intent": "", "action": "", "requested_slot": "", "clarification_round": 0})
    with patch.object(node, "save_chat_message", new=AsyncMock(return_value="id")) as save:
        output = await node.node_answer_output(initial, Runtime(context=QueryContext()))
        CHECK.assertEqual(save.call_args.kwargs["dialogue_state"], tracker)
        CHECK.assertTrue(output["history_assistant_saved"])


async def main():
    groups = [("答案与状态同次upsert、重复轮次幂等及完整快照不进入公开历史", check_atomic_snapshot_upsert),
              ("只取最新成功助手，无快照从空开始，错误快照不回退", check_latest_only_and_failed_records),
              ("跨服务重启恢复、失败/容量不足不提交、新轮次独立与清空重置", check_restart_failure_and_clear),
              ("默认live、环境stub、live无Mongo503及客户端不可指定状态/模式", check_mode_and_server_owned_state),
              ("恢复失败在写用户消息前拒绝，并释放会话预留", check_snapshot_load_failure_before_append),
              ("最终结果私有快照、公开摘要白名单及直接答案节点保存参数", check_final_private_state_and_direct_node)]
    with patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")), \
         patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")):
        with CHECK.assertLogs("zhanggui", level="INFO") as logs:
            for title, function in groups:
                await function()
                print("PASS:", title)
        CHECK.assertNotIn(PRIVATE, "\n".join(logs.output))
    print("PASS groups:", len(groups))


if __name__ == "__main__":
    asyncio.run(main())
