"""查询规划离线检查：模型全部替身，不连接数据库或外部接口。"""

import asyncio
from copy import deepcopy
import importlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lm.answer_utils import AnswerConfig
from app.query_process.agent.prompts.query_plan import build_query_plan_messages
from app.query_process.query_planning import (
    get_query_plan_context, load_query_plan_config, needs_query_plan, single_query_plan, validate_query_plan,
)

node_module = importlib.import_module("app.query_process.agent.nodes.node_query_plan")


def state():
    return {"rewritten_query": "B3-241H有哪些接口？如何安装底座？", "original_query": "B3-241H有哪些接口？如何安装底座？",
            "item_names": ["B3-241H"], "intent_status": "clear", "query_execution_mode": "live",
            "retrieval_plan": {"enabled_directions": ["question_vector", "hyde_vector", "web_search"]}}


def plan():
    return {"mode": "parallel", "subqueries": [
        {"id": "q1", "query": "B3-241H有哪些接口？", "item_names": ["B3-241H"], "depends_on": [],
         "use_hyde": False, "use_web": False},
        {"id": "q2", "query": "B3-241H如何安装底座？", "item_names": ["B3-241H"], "depends_on": [],
         "use_hyde": False, "use_web": False}]}


class QueryPlanChecks(unittest.TestCase):
    def test_simple_queries_skip(self):
        for query in ("B3-241H如何安装底座？", "请根据说明书，告诉我底座怎么安装", "如何判断是否兼容？", "小米的型号有哪些？"):
            with self.subTest(query=query), patch.dict(os.environ, {"QUERY_PLAN_ENABLED": "true"}):
                self.assertFalse(needs_query_plan({**state(), "original_query": query, "rewritten_query": query}))

    def test_complex_gate(self):
        for query in ("有哪些接口？如何安装？", "先查询网关协议，再判断设备兼容性", "介绍接口、安装步骤和故障排查"):
            with self.subTest(query=query), patch.dict(os.environ, {"QUERY_PLAN_ENABLED": "true"}):
                self.assertTrue(needs_query_plan({**state(), "original_query": query, "rewritten_query": query}))

    def test_original_is_checked(self):
        self.assertTrue(needs_query_plan({**state(), "rewritten_query": "如何使用B3-241H？"}))

    def test_gate_skips_stub_pending_answer_and_disabled(self):
        for changes in ({"query_execution_mode": "stub"}, {"intent_status": "needs_clarification"},
                        {"intent_status": "pending"}, {"answer": "已处理"}):
            self.assertFalse(needs_query_plan({**state(), **changes}))
        with patch.dict(os.environ, {"QUERY_PLAN_ENABLED": "false"}):
            self.assertFalse(needs_query_plan(state()))

    def test_prompt_has_no_history(self):
        messages = build_query_plan_messages({**state(), "chat_history": [{"content": "PRIVATE_OLD_HISTORY"}]})
        self.assertNotIn("PRIVATE_OLD_HISTORY", json.dumps(messages))
        self.assertEqual(len(messages), 2)

    def test_valid_plan_and_independent_copy(self):
        source, value = state(), plan()
        original_state, original_value = deepcopy(source), deepcopy(value)
        actual = validate_query_plan(value, source)
        actual["subqueries"][0]["item_names"].append("mutation")
        self.assertEqual(source, original_state)
        self.assertEqual(value, original_value)

    def test_sequential_two_layers(self):
        value = plan()
        value["mode"] = "sequential"
        value["subqueries"][1]["depends_on"] = ["q1"]
        actual = validate_query_plan(value, state())
        self.assertTrue(actual["subqueries"][0]["use_hyde"])
        self.assertFalse(actual["subqueries"][1]["use_hyde"])
        self.assertFalse(actual["subqueries"][0]["use_web"])
        self.assertFalse(value["subqueries"][0]["use_hyde"])
        disabled = {**state(), "retrieval_plan": {"enabled_directions": ["question_vector"]}}
        self.assertEqual(validate_query_plan(value, disabled), value)
        # 规范化可重复执行，不会再次改动或扩大方向。
        self.assertEqual(validate_query_plan(actual, state()), actual)

    def test_rejects_extra_missing_and_wrong_fields(self):
        values = [[], {}, {**plan(), "answer": "forbidden"}, {"mode": "parallel", "subqueries": "invalid"}]
        value = plan()
        value["subqueries"][0]["extra"] = 1
        values.append(value)
        for value in values:
            with self.assertRaises(ValueError):
                validate_query_plan(value, state())

    def test_rejects_wrong_bool_types(self):
        for flag in ("use_hyde", "use_web"):
            for invalid in (1, "false", None):
                value = plan()
                value["subqueries"][0][flag] = invalid
                with self.assertRaises(ValueError):
                    validate_query_plan(value, state())

    def test_rejects_expanded_or_missing_scope(self):
        for names in ([], ["小米"], ["B3-241H", "小米"], ["B3-241H", "B3-241H"], "B3-241H", [None]):
            value = plan()
            value["subqueries"][0]["item_names"] = names
            with self.assertRaises(ValueError):
                validate_query_plan(value, state())

    def test_unscoped_parent_cannot_invent_product(self):
        with self.assertRaises(ValueError):
            validate_query_plan(plan(), {**state(), "item_names": []})
        value = plan()
        for step in value["subqueries"]:
            step["item_names"] = []
        self.assertEqual(validate_query_plan(value, {**state(), "item_names": []}), value)

    def test_parent_scope_may_be_narrowed_per_step(self):
        self.assertEqual(validate_query_plan(plan(), {**state(), "item_names": ["B3-241H", "Other"]}), plan())

    def test_rejects_future_cycle_self_and_duplicate_dependencies(self):
        for dependencies in (["q1"], ["q2"], ["q3"], ["q1", "q1"], [1], "q1"):
            value = plan()
            value["mode"] = "sequential"
            value["subqueries"][0]["depends_on"] = dependencies
            with self.assertRaises(ValueError):
                validate_query_plan(value, state())

    def test_rejects_depth_three(self):
        value = plan()
        value["mode"] = "sequential"
        value["subqueries"][1]["depends_on"] = ["q1"]
        value["subqueries"].append({**deepcopy(value["subqueries"][1]), "id": "q3", "query": "第三个查询", "depends_on": ["q2"]})
        with self.assertRaises(ValueError):
            validate_query_plan(value, state())

    def test_rejects_four_steps_and_noncontinuous_ids(self):
        value = plan()
        value["subqueries"] *= 2
        with self.assertRaises(ValueError):
            validate_query_plan(value, state())
        value = plan()
        value["subqueries"][1]["id"] = "q3"
        with self.assertRaises(ValueError):
            validate_query_plan(value, state())

    def test_rejects_duplicate_blank_and_long_queries(self):
        for query in (plan()["subqueries"][0]["query"], "", " x ", "x" * 4001, None):
            value = plan()
            value["subqueries"][1]["query"] = query
            with self.assertRaises(ValueError):
                validate_query_plan(value, state())

    def test_multistep_length_budget_and_single_parent_preserved(self):
        value = plan()
        value["subqueries"][1]["query"] = "文" * 1601
        with self.assertRaises(ValueError):
            validate_query_plan(value, state())
        source = {**state(), "rewritten_query": "文" * 4000}
        self.assertEqual(validate_query_plan(single_query_plan(source), source)["subqueries"][0]["query"], "文" * 4000)

    def test_new_model_rejected_but_plain_technical_terms_allowed(self):
        for query in ("B3-241H和B3-242H的接口是否相同？", "HAK 180如何安装？"):
            value = plan()
            value["subqueries"][1]["query"] = query
            with self.assertRaises(ValueError):
                validate_query_plan(value, state())
        value = plan()
        value["subqueries"][1]["query"] = "B3-241H的HDMI接口如何使用？"
        self.assertEqual(validate_query_plan(value, state()), value)

    def test_rejects_mismatched_modes(self):
        for mode in ("single", "sequential", "unknown", []):
            with self.assertRaises(ValueError):
                validate_query_plan({**plan(), "mode": mode}, state())
        value = plan()
        value["subqueries"][1]["depends_on"] = ["q1"]
        with self.assertRaises(ValueError):
            validate_query_plan(value, state())

    def test_disabled_direction_cannot_be_enabled(self):
        source = {**state(), "retrieval_plan": {"enabled_directions": ["question_vector"]}}
        for flag in ("use_hyde", "use_web"):
            value = plan()
            value["subqueries"][0][flag] = True
            with self.assertRaises(ValueError):
                validate_query_plan(value, source)

    def test_single_fallback_preserves_parent(self):
        source = state()
        value = single_query_plan(source)
        self.assertEqual(value["subqueries"][0]["query"], source["rewritten_query"])
        self.assertEqual(validate_query_plan(value, source), value)
        value["subqueries"][0]["query"] = "删去一个目标"
        with self.assertRaises(ValueError):
            validate_query_plan(value, source)

    def test_context_legacy_aliases_and_invalid_state(self):
        self.assertEqual(get_query_plan_context({"original_question": "旧命名问题"})["query"], "旧命名问题")
        for invalid in ({}, [], {"rewritten_query": "x", "item_names": "bad"}):
            with self.assertRaises(ValueError):
                get_query_plan_context(invalid)

    def test_config_limits(self):
        env = {"OPENAI_API_BASE": "https://example.test/v1", "OPENAI_API_KEY": "fake-key"}
        with patch.dict(os.environ, env, clear=True), patch("app.query_process.query_planning.load_dotenv"):
            config = load_query_plan_config()
            self.assertEqual((config.timeout, config.max_attempts), (25, 2))
            self.assertNotIn("fake-key", repr(config))
            for key, value in (("QUERY_PLAN_TIMEOUT", "31"), ("QUERY_PLAN_MAX_ATTEMPTS", "3")):
                with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                    load_query_plan_config()


class QueryPlanNodeChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = AnswerConfig("fake", "https://example.test/v1", "fake-key", timeout=1)

    async def test_node_success_one_call_no_mutation(self):
        source, original = state(), deepcopy(state())
        with patch.object(node_module, "load_query_plan_config", return_value=self.config), \
                patch.object(node_module, "generate_answer", AsyncMock(return_value=json.dumps(plan()))) as model:
            result = await node_module.node_query_plan(source)
        self.assertEqual(result["query_plan"], plan())
        self.assertEqual(result["subquery_results"], {})
        self.assertEqual(result["query_round"], 0)
        self.assertEqual(source, original)
        self.assertEqual(model.await_count, 1)
        self.assertFalse(model.await_args.kwargs["is_stream"])

    async def test_simple_and_stub_never_call_model(self):
        for source in ({**state(), "original_query": "如何安装？", "rewritten_query": "如何安装？"},
                       {**state(), "query_execution_mode": "stub"}):
            with patch.object(node_module, "generate_answer", AsyncMock()) as model:
                result = await node_module.node_query_plan(source)
                model.assert_not_awaited()
                self.assertEqual(result["query_plan"]["mode"], "single")

    async def test_invalid_json_schema_and_duplicate_keys_fall_back_without_retry(self):
        for raw in ("not-json", "{}", '{"mode":"single","mode":"parallel","subqueries":[]}',
                    json.dumps({**plan(), "subqueries": []})):
            with patch.object(node_module, "load_query_plan_config", return_value=self.config), \
                    patch.object(node_module, "generate_answer", AsyncMock(return_value=raw)) as model:
                result = await node_module.node_query_plan(state())
                self.assertEqual(model.await_count, 1)
                self.assertEqual(result["query_plan"], single_query_plan(state()))
                self.assertIn("QUERY_PLAN_FALLBACK", result["retrieval_warnings"])

    async def test_model_failure_safe_log(self):
        source = state()
        with patch.object(node_module, "load_query_plan_config", return_value=self.config), \
                patch.object(node_module, "generate_answer", AsyncMock(side_effect=RuntimeError("SECRET_ERROR"))), \
                self.assertLogs("zhanggui", level="INFO") as captured:
            result = await node_module.node_query_plan(source)
        combined = "\n".join(captured.output)
        self.assertNotIn("SECRET_ERROR", combined)
        self.assertNotIn(source["rewritten_query"], combined)
        self.assertEqual(result["query_plan"]["mode"], "single")

    async def test_config_failure_falls_back(self):
        with patch.object(node_module, "load_query_plan_config", side_effect=ValueError("bad-config")), \
                patch.object(node_module, "generate_answer", AsyncMock()) as model:
            result = await node_module.node_query_plan(state())
            model.assert_not_awaited()
            self.assertIn("QUERY_PLAN_FALLBACK", result["retrieval_warnings"])

    async def test_cancellation_propagates(self):
        with patch.object(node_module, "load_query_plan_config", return_value=self.config), \
                patch.object(node_module, "generate_answer", AsyncMock(side_effect=asyncio.CancelledError)), \
                self.assertRaises(asyncio.CancelledError):
            await node_module.node_query_plan(state())


if __name__ == "__main__":
    unittest.main(verbosity=2)
