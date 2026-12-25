"""真实编译主图的离线评估测试，替换模型和检索服务，禁止创建数据库连接。"""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.query_process import query_execution
from app.query_process.tuning import use_query_profile
from kb.eval import pipeline
from kb.history import MongoHistoryStore
from kb.query_process.registry import get_query_node_registry


class EvalGraphTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.guards = [
            stack.enter_context(patch.object(owner, name, side_effect=AssertionError("unexpected I/O")))
            for owner, name in [(socket.socket, "connect"), (socket, "create_connection"),
                                (MongoHistoryStore, "__init__"), (MongoHistoryStore, "load_history"),
                                (MongoHistoryStore, "load_dialogue_state"), (MongoHistoryStore, "save_answer"),
                                (MongoHistoryStore, "update_user_context")]
        ]
        self.guards.append(stack.enter_context(patch(
            "app.query_process.agent.nodes.node_answer_output.save_chat_message")))
        self.plans, self.inputs, self.prompts = [], [], []

        async def understand(query, history, snapshot):
            self.assertEqual(history, [])
            if query == "PRIVATE_FAILURE":
                raise ValueError("PRIVATE_EXCEPTION")
            return {"intent": "knowledge_query", "confidence": 1., "rewritten_query": query,
                    "item_names": [], "operation": "start", "needs_clarification": query == "PRIVATE_CLARIFY"}

        async def plan(messages, **kwargs):
            ctx = json.loads(messages[-1]["content"])
            self.plans.append(ctx)
            steps = [{"id": f"q{i}", "query": query, "item_names": [], "depends_on": [],
                      "use_hyde": False, "use_web": ctx["use_web"]}
                     for i, query in enumerate(("有哪些接口？", "如何安装？"), 1)]
            return json.dumps({"mode": "parallel", "subqueries": steps})

        def search(state):
            self.inputs.append((state["session_id"], state["original_query"], state["retrieval_plan"]))
            return {}

        def rerank(state):
            if state["original_query"] == "PRIVATE_EMPTY":
                return {"reranked_docs": []}
            pk = 2 if state["original_query"] == "如何安装？" else 1
            text = f"文档{pk} 的正文和预算外尾部"
            return {"reranked_docs": [{"pk": pk, "source_type": "milvus", "evidence_id": f"doc{pk}", "text": text}]}

        async def generate(messages, **kwargs):
            self.assertFalse(kwargs["is_stream"])
            payload = json.loads(messages[-1]["content"])
            self.prompts.append(payload)
            return "PRIVATE_答复[1][12] [A]。"

        registry = get_query_node_registry()
        registry.update(node_search_embedding=search, node_search_embedding_hyde=lambda state: {},
                        node_rerank=rerank)
        stack.enter_context(patch("kb.query_process.registry.get_query_node_registry", return_value=registry))
        stack.enter_context(patch.object(query_execution, "node_search_embedding", search))
        stack.enter_context(patch.object(query_execution, "node_rerank", rerank))
        stack.enter_context(patch.dict(os.environ, QUERY_PLAN_ENABLED="true"))
        stack.enter_context(patch("app.query_process.dialogue.understanding.understand_turn", understand))
        prefix = "app.query_process.agent.nodes."
        stack.enter_context(patch(prefix + "node_query_plan.load_query_plan_config",
                                  return_value=type("Config", (), {"timeout": 1})()))
        stack.enter_context(patch(prefix + "node_query_plan.generate_answer", plan))
        stack.enter_context(patch(prefix + "node_answer_output.generate_answer", generate))
        stack.enter_context(patch(prefix + "node_answer_output.MAX_DOC_CHARS", 7))
        self.web_config = stack.enter_context(patch(prefix + "node_web_search_mcp.load_web_search_config",
                                                   return_value=type("Config", (), {"api_key": "offline"})()))
        self.web = stack.enter_context(patch(prefix + "node_web_search_mcp.search_web_mcp",
                                             new_callable=AsyncMock, return_value=[]))

    def tearDown(self):
        for guard in self.guards:
            guard.assert_not_called()

    async def test_local_single_multi_clarification_and_failure(self):
        questions = ["PRIVATE_单题", "有哪些接口，如何安装？", "PRIVATE_FAILURE", "PRIVATE_EMPTY", "PRIVATE_CLARIFY"]
        with self.assertLogs("zhanggui", "INFO") as logs:
            rows = await pipeline.step_3_run_pipeline(questions)
        self.assertEqual(rows["answer_status"], ["generated", "generated", "error:ValueError",
                                                 "insufficient_evidence", "needs_clarification"])
        self.assertEqual(rows["answer"][:3], ["PRIVATE_答复 [A]。", "PRIVATE_答复 [A]。", ""])
        prompt_texts = [[doc["text"] for doc in payload["documents"]] for payload in self.prompts]
        self.assertEqual(rows["contexts"], [*prompt_texts, [], [], []])
        self.assertEqual([len(x) for x in prompt_texts], [1, 2])
        self.assertIn("subquestions", self.prompts[1])
        self.assertTrue(all(len(t) == 7 and "尾部" not in t for row in prompt_texts for t in row))
        self.assertFalse(self.plans[0]["use_web"])
        self.assertTrue(all("web_search" not in p["enabled_directions"] for _, _, p in self.inputs))
        self.assertEqual(len({sid for sid, _, _ in self.inputs}), 3)
        self.web_config.assert_not_called()
        self.web.assert_not_awaited()
        self.assertNotIn("PRIVATE_", "\n".join(logs.output))

    async def test_web_opt_in_keeps_mongo_disabled(self):
        rows = await pipeline.step_3_run_pipeline(["有哪些接口，如何安装？", "单题"], local_only=False)
        self.assertEqual(rows["answer_status"], ["generated", "generated"])
        self.assertTrue(self.plans[0]["use_web"])
        self.assertEqual(self.web.await_count, 3)  # 两个独立子题及一条普通题。

    async def test_local_policy_preserves_generated_plan_budgets(self):
        for profile, expected in [("baseline", (5, 10)), ("recall", (10, 20))]:
            with use_query_profile(profile):
                rows = await pipeline.step_3_run_pipeline(["有哪些接口，如何安装？", "单题"])
            self.assertEqual(rows["answer_status"], ["generated", "generated"])
            self.assertEqual(len(self.inputs), 3)
            for _, _, plan in self.inputs:
                self.assertEqual((plan["branch_top_k"], plan["rrf_top_k"]), expected)
                self.assertNotIn("web_search", plan["enabled_directions"])
            self.inputs.clear()
        self.web_config.assert_not_called()

    async def test_heartbeat_and_cancellation(self):
        graph = AsyncMock()
        entered = asyncio.Event()
        async def waiting(*args, **kwargs):
            entered.set()
            await asyncio.Future()
        graph.ainvoke.side_effect = waiting
        with patch.object(pipeline, "build_query_graph", return_value=graph), \
                patch.object(pipeline, "_PROGRESS_SECONDS", .001), self.assertLogs("zhanggui") as logs:
            run = asyncio.create_task(pipeline.step_3_run_pipeline(["PRIVATE_WAIT"]))
            await entered.wait()
            await asyncio.sleep(.025)
            run.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await run
        self.assertIn("等待查询主图", "\n".join(logs.output))
        self.assertNotIn("PRIVATE_", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
