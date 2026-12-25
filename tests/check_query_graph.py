"""查询主图离线流程验证：真实 LangGraph 和占位节点，分支/延迟/失败使用替身。"""

import asyncio
from collections import Counter
from copy import deepcopy
import logging
from pathlib import Path
import socket
import sys
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kb.query_process.main_graph import build_query_graph
from kb.query_process.registry import get_query_node_registry
from workflow_logging import configure_logging, log_async_step, log_step, logger


CHECK = TestCase()
CONFIRM = "node_item_name_confirm"
SEARCH = "node_search_embedding"
HYDE = "node_search_embedding_hyde"
KG = "node_query_kg"
WEB = "node_web_search_mcp"
RRF = "node_rrf"
RERANK = "node_rerank"
ANSWER = "node_answer_output"
NODES = {CONFIRM, SEARCH, HYDE, KG, WEB, RRF, RERANK, ANSWER}
DIRECTIONS = {"question_vector", "hyde_vector", "knowledge_graph", "web_search"}


class RecordedMessages(logging.Handler):
    """同时保留内存日志断言和正常终端/文件日志，不替换项目 handler。"""

    def __init__(self):
        super().__init__(logging.INFO)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def initial_state(*, stub=True):
    """只使用人工测试数据；stub 必须由调用者显式开启。"""
    state = {
        "task_id": "query-graph-offline-check",
        "session_id": "query-graph-offline-session",
        "original_question": "PRIVATE_QUESTION_网关怎么配置",
        "chat_history": [{"role": "user", "content": "PRIVATE_HISTORY_上一轮问题"}],
    }
    if stub:
        state["query_execution_mode"] = "stub"
    return state


async def invoke_unchanged(graph, state):
    """限制执行时间并校验共享状态合并没有原地修改调用者输入。"""
    before = deepcopy(state)
    result = await asyncio.wait_for(graph.ainvoke(state), timeout=10)
    CHECK.assertEqual(state, before)
    return result


def check_full_route(result):
    """只检查依赖偏序，不把并行节点的偶然执行顺序当作契约。"""
    trace = result["query_node_trace"]
    CHECK.assertEqual(Counter(trace), Counter({name: 1 for name in NODES}))
    for upstream, downstream in (
        (CONFIRM, SEARCH), (CONFIRM, HYDE), (CONFIRM, KG), (CONFIRM, WEB),
        (SEARCH, RRF), (HYDE, RRF), (KG, RRF), (RRF, RERANK), (WEB, RERANK), (RERANK, ANSWER),
    ):
        CHECK.assertLess(trace.index(upstream), trace.index(downstream))
    CHECK.assertEqual(set(result["retrieval_results"]), DIRECTIONS)
    CHECK.assertEqual(result["retrieval_status"], "stub_complete")
    CHECK.assertEqual(result["answer_status"], "stub")
    CHECK.assertEqual(result["answer"], "")


async def check_short_circuits():
    """替换确认节点，验证澄清和前置回答经过真实输出节点直接结束。"""
    cases = (
        ({"intent_status": "needs_clarification",
          "clarification_question": "PRIVATE_CLARIFICATION_请确认型号"},
         "PRIVATE_CLARIFICATION_请确认型号", "needs_clarification", "needs_clarification"),
        ({"intent_status": "needs_clarification",
          "clarification_question": "PRIVATE_CLARIFICATION_不会覆盖已有回答",
          "answer": "PRIVATE_ANSWER_已有追问"},
         "PRIVATE_ANSWER_已有追问", "needs_clarification", "needs_clarification"),
        ({"intent_status": "pending", "answer": "PRIVATE_ANSWER_前置拒答",
          "answer_status": "insufficient_evidence"},
         "PRIVATE_ANSWER_前置拒答", "insufficient_evidence", "stub_complete"),
    )
    for updates, answer, answer_status, retrieval_status in cases:
        @log_step
        def fixture_confirm(state):
            return {**deepcopy(updates), "query_node_trace": [CONFIRM]}

        registry = get_query_node_registry()
        registry[CONFIRM] = fixture_confirm
        with patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
            graph = build_query_graph()
        # 本组只验证主图路由与前置答案透传，显式骨架避免新增的真实答案存档。
        result = await invoke_unchanged(graph, initial_state(stub=True))
        CHECK.assertEqual(result["query_node_trace"], [CONFIRM, ANSWER])
        CHECK.assertEqual(result["answer"], answer)
        CHECK.assertEqual(result["answer_status"], answer_status)
        CHECK.assertEqual(result["retrieval_status"], retrieval_status)
        CHECK.assertFalse(result.get("retrieval_results"))
        CHECK.assertFalse(result.get("retrieved_chunks"))
        CHECK.assertFalse(result.get("reranked_chunks"))


async def check_delayed_branches(*, web_first):
    """仅替身使用事件控制完成先后；验证两处汇合等待且下游只运行一次。"""
    question_done, hyde_done, kg_done, web_done = (asyncio.Event() for _ in range(4))
    finished = []

    def branch_update(name, direction):
        return {"query_node_trace": [name], "retrieval_results": {direction: {
            "query": "PRIVATE_REWRITTEN_人工查询", "chunks": [],
            "status": "skipped", "error_code": "TEST_FIXTURE",
        }}}

    @log_async_step
    async def delayed_question(state):
        if web_first:
            await web_done.wait()
        await asyncio.sleep(0.01)
        finished.append(SEARCH)
        question_done.set()
        return branch_update(SEARCH, "question_vector")

    @log_async_step
    async def delayed_kg(state):
        if web_first:
            await web_done.wait()
        await asyncio.sleep(0.01)
        finished.append(KG)
        kg_done.set()
        return branch_update(KG, "knowledge_graph")

    @log_async_step
    async def delayed_hyde(state):
        await question_done.wait()
        await kg_done.wait()
        await asyncio.sleep(0.01)
        finished.append(HYDE)
        hyde_done.set()
        return branch_update(HYDE, "hyde_vector")

    @log_async_step
    async def delayed_web(state):
        if not web_first:
            await question_done.wait()
            await kg_done.wait()
            await hyde_done.wait()
        await asyncio.sleep(0.01)
        finished.append(WEB)
        web_done.set()
        return branch_update(WEB, "web_search")

    @log_async_step
    async def probe_rrf(state):
        CHECK.assertTrue(question_done.is_set())
        CHECK.assertTrue(hyde_done.is_set())
        CHECK.assertTrue(kg_done.is_set())
        CHECK.assertIn("question_vector", state["retrieval_results"])
        CHECK.assertIn("hyde_vector", state["retrieval_results"])
        CHECK.assertIn("knowledge_graph", state["retrieval_results"])
        finished.append(RRF)
        return {"query_node_trace": [RRF], "retrieved_chunks": []}

    @log_async_step
    async def probe_rerank(state):
        CHECK.assertIn(RRF, finished)
        CHECK.assertTrue(web_done.is_set())
        CHECK.assertEqual(set(state["retrieval_results"]), DIRECTIONS)
        finished.append(RERANK)
        return {"query_node_trace": [RERANK], "reranked_chunks": []}

    registry = get_query_node_registry()
    registry.update({SEARCH: delayed_question, HYDE: delayed_hyde, KG: delayed_kg, WEB: delayed_web,
                     RRF: probe_rrf, RERANK: probe_rerank})
    with patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
        graph = build_query_graph()
    result = await invoke_unchanged(graph, initial_state())
    check_full_route(result)
    CHECK.assertEqual(Counter(finished), Counter({name: 1 for name in (SEARCH, HYDE, KG, WEB, RRF, RERANK)}))
    for local in (SEARCH, HYDE, KG):
        if web_first:
            CHECK.assertLess(finished.index(WEB), finished.index(local))
        else:
            CHECK.assertLess(finished.index(local), finished.index(WEB))
        CHECK.assertLess(finished.index(local), finished.index(RRF))
    CHECK.assertLess(finished.index(WEB), finished.index(RERANK))
    CHECK.assertLess(finished.index(RRF), finished.index(RERANK))


async def run_checks():
    """八组检查共用禁网守卫，写出可供人工核对的节点生命周期日志。"""
    log_path = configure_logging(ROOT / "outputs" / "query_graph_test_logs")
    recorder = RecordedMessages()
    logger.addHandler(recorder)
    passed = []
    try:
        with patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")) as connect, \
             patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")) as raw_connect:
            logger.info("[query_graph_check] 场景=真实占位节点完整路线 | 不调用外部服务")
            state = initial_state()
            graph = build_query_graph()
            result = await invoke_unchanged(graph, state)
            check_full_route(result)
            CHECK.assertEqual(result["task_id"], state["task_id"])
            CHECK.assertEqual(result["chat_history"], state["chat_history"])
            for branch in result["retrieval_results"].values():
                CHECK.assertEqual(branch["status"], "skipped")
                CHECK.assertEqual(branch["chunks"], [])
                CHECK.assertEqual(branch["error_code"], "STUB_NOT_IMPLEMENTED")
            passed.append("真实图八节点各执行一次、依赖偏序、四路状态合并与输入不变")

            messages = "\n".join(recorder.messages)
            for name in NODES:
                CHECK.assertIn(f"[{name}] 开始", messages)
                CHECK.assertIn(f"[{name}] 完成", messages)
            CHECK.assertIn("耗时=", messages)
            CHECK.assertIn("分支=显式骨架测试", messages)
            CHECK.assertNotIn("PRIVATE_", messages)
            passed.append("实际图生命周期日志、条件分支日志及正文脱敏")

            logger.info("[query_graph_check] 场景=前置回答与澄清短路 | 使用确认节点替身")
            await check_short_circuits()
            passed.append("澄清、已有追问和前置拒答直达输出，跳过全部召回与重排")

            @log_step
            def clear_confirm(state):
                return {"intent_status": "clear", "rewritten_question": state["original_question"],
                        "rewritten_query": state["original_question"],
                        "query_node_trace": [CONFIRM]}

            registry = get_query_node_registry()
            registry[CONFIRM] = clear_confirm
            search_node = registry[SEARCH]
            hyde_node = registry[HYDE]
            web_node = registry[WEB]
            answer_node = registry[ANSWER]
            # 此组只验明确意图的路由；真实检索由专门的离线服务替身测试覆盖。
            registry[SEARCH] = lambda state: search_node({**state, "query_execution_mode": "stub"})
            async def offline_hyde(state):
                return await hyde_node({**state, "query_execution_mode": "stub"})
            registry[HYDE] = offline_hyde
            async def offline_web(state):
                return await web_node({**state, "query_execution_mode": "stub"})
            registry[WEB] = offline_web
            async def offline_answer(state):
                return await answer_node({**state, "query_execution_mode": "stub"})
            registry[ANSWER] = offline_answer
            with patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
                clear_graph = build_query_graph()
            check_full_route(await invoke_unchanged(clear_graph, initial_state(stub=False)))
            passed.append("确认节点替身返回明确状态，正确进入并行召回")

            logger.info("[query_graph_check] 场景=意图未确认且未显式开启骨架模式 | 预期拒绝执行")
            offset = len(recorder.messages)
            pending = initial_state(stub=False)
            before = deepcopy(pending)
            # 意图节点已有真实业务；用未确认输出替身单独检验路由拒绝契约。
            @log_step
            def pending_confirm(state):
                return {"intent_status": "pending", "query_node_trace": [CONFIRM]}

            registry = get_query_node_registry()
            registry[CONFIRM] = pending_confirm
            with patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
                pending_graph = build_query_graph()
            with CHECK.assertRaises(ValueError):
                await asyncio.wait_for(pending_graph.ainvoke(pending), timeout=10)
            CHECK.assertEqual(pending, before)
            messages = "\n".join(recorder.messages[offset:])
            CHECK.assertIn("异常类型=ValueError", messages)
            for name in NODES - {CONFIRM}:
                CHECK.assertNotIn(f"[{name}] 开始", messages)
            passed.append("pending 未显式开启 stub 时拒绝继续，保持输入且不执行下游")

            for web_first in (True, False):
                logger.info("[query_graph_check] 场景=并行完成先后 | Web先完成=%s | 使用延迟替身", web_first)
                await check_delayed_branches(web_first=web_first)
                passed.append(f"Web{'先' if web_first else '后'}于本地召回完成，两处汇合等待且仅执行一次")

            @log_async_step
            async def failing_web(state):
                await asyncio.sleep(0.01)
                raise RuntimeError("PRIVATE_ERROR_正文密钥及签名URL不得进入日志")

            registry = get_query_node_registry()
            registry[WEB] = failing_web
            with patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
                failure_graph = build_query_graph()
            logger.info("[query_graph_check] 场景=异步分支失败 | 预期异常传播并停止汇合下游")
            offset = len(recorder.messages)
            failed_input = initial_state()
            before = deepcopy(failed_input)
            with CHECK.assertRaises(RuntimeError):
                await asyncio.wait_for(failure_graph.ainvoke(failed_input), timeout=10)
            CHECK.assertEqual(failed_input, before)
            messages = "\n".join(recorder.messages[offset:])
            CHECK.assertIn("异常类型=RuntimeError", messages)
            CHECK.assertIn("位置=", messages)
            CHECK.assertNotIn("PRIVATE_", "\n".join(recorder.messages))
            for name in (RRF, RERANK, ANSWER):
                CHECK.assertNotIn(f"[{name}] 开始", messages)
            connect.assert_not_called()
            raw_connect.assert_not_called()
            passed.append("异步失败传播、停止下游、输入不变及异常消息脱敏，全程无网络")
        logger.info("[query_graph_check] 完成 | 检查组数=%d | 结论=骨架流程通过 | 真实业务=尚未验收", len(passed))
    finally:
        logger.removeHandler(recorder)
        recorder.close()
    for name in passed:
        print("PASS:", name)
    print("PASS groups:", len(passed))
    print("LOG:", log_path)


if __name__ == "__main__":
    asyncio.run(run_checks())
