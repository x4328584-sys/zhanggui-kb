"""历史串题对抗回归：真实事故形状、通用主体防护、类别补充及上下文隔离。"""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.dialogue.state import validate_dialogue_state
from app.query_process.dialogue import understanding as INTENT
from app.query_process.agent.prompts.intent import build_intent_messages
from app.lm.answer_utils import AnswerConfig


def understood(**updates):
    result = {"intent": "knowledge_query", "confidence": 0.95,
              "rewritten_query": "华为最新显示器有哪些型号？", "item_names": [],
              "operation": "start", "needs_clarification": False}
    return {**result, **updates}


def old_context():
    snapshot = validate_dialogue_state({})
    snapshot["confirmed_entities"] = [{"entity_id": "old-huawei", "name": "华为 MateView",
                                       "source": "milvus"}]
    history = [{"role": "user" if i % 2 == 0 else "assistant",
                "text": "华为显示器、最新显示器的参数与型号"} for i in range(12)]
    return history, snapshot


class TopicConsistencyTests(unittest.IsolatedAsyncioTestCase):
    async def turn(self, query, *, snapshot=None, history=None, understanding=None, task="topic-regression"):
        old_history, old_snapshot = old_context()
        history = old_history if history is None else history
        snapshot = old_snapshot if snapshot is None else snapshot
        original = deepcopy((history, snapshot))
        model = AsyncMock(return_value=understanding or understood())
        align = MagicMock(side_effect=AssertionError("不应使用历史商品访问对齐服务"))
        result = await process_dialogue_turn(query, history, snapshot, task, understand=model, align=align)
        self.assertEqual((history, snapshot), original)
        self.assertEqual(result["dialogue_state"], validate_dialogue_state(result["dialogue_state"]))
        model.assert_awaited_once()
        align.assert_not_called()
        return result

    async def test_exact_reported_incident(self):
        # 原样故障：knowledge_query + start + names=[]，却把小米改写成华为最新显示器。
        result = await self.turn("小米的型号有哪些")
        self.assertEqual(result["rewritten_query"], "小米的型号有哪些")
        self.assertEqual(result["intent_status"], "needs_clarification")
        self.assertIn("哪类产品", result["clarification_question"])
        self.assertNotIn("准确的商品名称或型号", result["clarification_question"])
        self.assertEqual(result["item_names"], [])
        self.assertEqual(result["confirmed_entities"], [])
        self.assertEqual(result["dialogue_state"]["confirmed_entities"], [])
        self.assertEqual(result["chat_history"], [])
        self.assertEqual(result["dialogue_state"]["pending"]["requested_slot"], "question")

    async def test_arbitrary_brand_and_falsely_continued_catalog(self):
        for brand in ("星河", "Acme", "海尔"):
            with self.subTest(brand=brand):
                result = await self.turn(brand + "有哪些型号", understanding=understood(
                    operation="continue", item_names=["华为 MateView"]))
                self.assertEqual(result["rewritten_query"], brand + "有哪些型号")
                self.assertEqual(result["item_names"], [])
                self.assertEqual(result["dialogue_state"]["confirmed_entities"], [])
                self.assertEqual(result["intent_status"], "needs_clarification")
                self.assertEqual(result["chat_history"], [])

    async def test_scoped_catalog_is_not_specific_model_selection(self):
        result = await self.turn("星河显示器有哪些型号", understanding=understood(
            intent="product_query", operation="continue", item_names=["华为 MateView"]))
        self.assertEqual(result["intent_status"], "clear")
        self.assertEqual(result["intent_summary"], "knowledge_query")
        self.assertEqual(result["rewritten_query"], "星河显示器有哪些型号")
        self.assertEqual(result["item_names"], [])
        self.assertIsNone(result["dialogue_state"]["pending"])

    async def test_category_supplement_after_persistence_roundtrip(self):
        first = await self.turn("小米的型号有哪些")
        restored = json.loads(json.dumps(first["dialogue_state"], ensure_ascii=False))
        result = await self.turn("显示器", snapshot=restored, task="category-supplement",
            understanding=understood(intent="product_query", item_names=["华为 MateView"], operation="start"))
        self.assertEqual(result["rewritten_query"], "小米的显示器有哪些型号？")
        self.assertEqual(result["intent_status"], "clear")
        self.assertEqual(result["item_names"], [])
        self.assertEqual(result["chat_history"], [])
        self.assertIsNone(result["dialogue_state"]["pending"])

    async def test_catalog_replaces_pending_product_candidates(self):
        _, snapshot = old_context()
        snapshot["pending"] = {"question": "华为显示器怎么调亮度", "item_names": ["华为显示器"],
            "confirmed_entities": [], "candidates": deepcopy(snapshot["confirmed_entities"]),
            "requested_slot": "item_names", "clarification_round": 2}
        result = await self.turn("星河的型号有哪些", snapshot=snapshot)
        pending = result["dialogue_state"]["pending"]
        self.assertEqual(pending["question"], "星河的型号有哪些")
        self.assertEqual(pending["candidates"], [])
        self.assertEqual(pending["clarification_round"], 1)

    async def test_start_and_interrupt_cannot_replace_arbitrary_current_question(self):
        for operation in ("start", "interrupt"):
            with self.subTest(operation=operation):
                result = await self.turn("什么是向量数据库？", understanding=understood(operation=operation))
                self.assertEqual(result["rewritten_query"], "什么是向量数据库？")
                self.assertEqual(result["item_names"], [])
                self.assertEqual(result["chat_history"], [])
                self.assertEqual(result["intent_status"], "clear")

    async def test_start_drops_unsupported_historical_entity(self):
        result = await self.turn("星河显示器如何校准", understanding=understood(
            intent="product_query", item_names=["华为 MateView"]))
        self.assertEqual(result["rewritten_query"], "星河显示器如何校准")
        self.assertEqual(result["intent_status"], "needs_clarification")
        self.assertEqual(result["confirmed_entities"], [])

    async def test_mislabeled_continue_subject_drift_stops_retrieval(self):
        result = await self.turn("星河显示器支持HDR吗", understanding=understood(
            rewritten_query="华为 MateView 支持 HDR 吗", operation="continue"))
        self.assertEqual(result["rewritten_query"], "星河显示器支持HDR吗")
        self.assertEqual(result["intent_status"], "needs_clarification")
        self.assertEqual(result["confirmed_entities"], [])
        self.assertEqual(result["chat_history"], [])

    async def test_continue_cannot_add_old_scope_while_retaining_current_subject(self):
        result = await self.turn("星河显示器支持HDR吗", understanding=understood(
            rewritten_query="星河显示器和华为 MateView 支持HDR吗", operation="continue",
            item_names=["华为 MateView"]))
        self.assertEqual(result["rewritten_query"], "星河显示器支持HDR吗")
        self.assertEqual(result["intent_status"], "needs_clarification")
        self.assertEqual(result["confirmed_entities"], [])
        self.assertEqual(result["chat_history"], [])

    async def test_unhelpful_category_reply_preserves_pending_brand(self):
        first = await self.turn("小米的型号有哪些")
        result = await self.turn("还没想好", snapshot=first["dialogue_state"], task="category-unclear",
                                understanding=understood(operation="continue"))
        self.assertEqual(result["rewritten_query"], "小米的型号有哪些")
        self.assertEqual(result["intent_status"], "needs_clarification")
        self.assertIn("哪类产品", result["clarification_question"])

    async def test_confirmed_pronoun_keeps_subject_and_current_history(self):
        result = await self.turn("它支持HDR吗", understanding=understood(
            intent="product_query", rewritten_query="华为 MateView 支持 HDR 吗", operation="continue"))
        self.assertEqual(result["item_names"], ["华为 MateView"])
        self.assertEqual(result["intent_status"], "clear")
        self.assertNotIn("chat_history", result)

    async def test_clear_new_catalog_isolates_prompt_before_model(self):
        history, snapshot = old_context()
        messages = build_intent_messages("星河显示器有哪些型号", history, snapshot)
        payload = json.loads(messages[1]["content"])
        self.assertEqual(payload["current_query"], "星河显示器有哪些型号")
        self.assertEqual(payload["recent_history"], [])
        self.assertEqual(payload["dialogue_context"], {"confirmed_entities": [], "pending": None})
        self.assertNotIn("华为", messages[1]["content"])

    async def test_model_understanding_guard_has_no_extra_model_round(self):
        history, snapshot = old_context()
        config = AnswerConfig("mock", "https://example.invalid/v1", "fake", timeout=2)
        with patch.object(INTENT, "load_intent_config", return_value=config), \
                patch.object(INTENT, "generate_answer", AsyncMock(return_value=json.dumps(understood()))) as generate:
            result = await INTENT.understand_turn("小米的型号有哪些", history, snapshot)
        generate.assert_awaited_once()
        self.assertEqual(result["rewritten_query"], "小米的型号有哪些")
        self.assertTrue(result["needs_clarification"])

    async def test_logs_do_not_include_current_or_history_content(self):
        private = "PRIVATE_TOPIC_CONTENT"
        with self.assertLogs("zhanggui", "DEBUG") as capture:
            await self.turn(private + "有哪些型号", history=[{"role": "user", "text": private}])
        text = "\n".join(capture.output)
        self.assertNotIn(private, text)
        self.assertNotIn("华为", text)
        self.assertIn("[intent.consistency]", text)
        self.assertIn("耗时=", text)


if __name__ == "__main__":
    original_connect = socket.socket.connect

    def offline_connect(sock, address):
        if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1"}:
            return original_connect(sock, address)
        raise AssertionError("离线测试禁止外部网络")

    with patch.object(socket.socket, "connect", new=offline_connect):
        unittest.main(verbosity=2)
