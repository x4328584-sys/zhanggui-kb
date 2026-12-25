"""HyDE生成、增强文本检索与八节点主图的离线验证，不访问模型或数据库。"""

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import importlib
import inspect
import json
from pathlib import Path
import socket
import sys
from unittest import TestCase
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from check_search_embedding import DENSE, SPARSE, RAW, SETTINGS, services

NODE = importlib.import_module("app.query_process.agent.nodes.node_search_embedding_hyde")
LEGACY = importlib.import_module("kb.query_process.node_search_embedding_hyde")
CHECK = TestCase()
SECRET = "PRIVATE_HYDE_TEST"
LLM = replace(SETTINGS, llm_base="https://example.invalid/v1", llm_key=SECRET + "_key",
              llm_model="qwen-flash", timeout=3, attempts=1)
CONFIG = NODE.HyDEConfig(SETTINGS, LLM, max_tokens=128, max_chars=256)
DOC = SECRET + "_假设文档；仅用于召回，不是数据库事实。"
RUNNER = None


def state(**updates):
    current = {
        "task_id": "hyde-task", "session_id": "hyde-session", "original_question": SECRET + "_原问题",
        "rewritten_query": SECRET + "_精准问题", "item_names": [RAW[0][0]["entity"]["item_name"]],
        "hypothetical_answer": "stale hypothesis", "hyde_chunks": [{"content": "stale hyde"}],
        "hyde_dense_vector": [9.0], "hyde_sparse_vector": {9: 9.0},
        "query_dense_vector": [1.0], "query_sparse_vector": {1: 1.0},
        "embedding_chunks": [{"evidence_id": "direct", "content": SECRET + "_直接召回"}],
        "retrieval_results": {
            "question_vector": {"query": "direct", "chunks": [{"content": "direct"}], "status": "complete"},
            "hyde_vector": {"query": "stale", "chunks": [{"content": "stale"}], "status": "complete"},
        }, "query_node_trace": [],
    }
    current.update(updates)
    return current


def response(content=DOC, *, finish="stop", **message):
    return {"choices": [{"finish_reason": finish,
                         "message": {"role": "assistant", "content": content, **message}}]}


@contextmanager
def generation(reply=None):
    """实际步骤1只替换HTTP边界，Session生命周期和响应校验仍真实执行。"""
    session = MagicMock()
    session.__enter__.return_value = session
    with patch.object(NODE.requests, "Session", return_value=session), \
         patch.object(NODE, "post_service_json", return_value=response() if reply is None else reply) as post:
        yield session, post


def invoke_unchanged(current):
    before = deepcopy(current)
    result = NODE.node_search_embedding_hyde(current)
    CHECK.assertEqual(current, before)
    return result


def assert_empty(result, status, code):
    CHECK.assertEqual(result["hypothetical_answer"], "")
    CHECK.assertEqual(result["hyde_chunks"], [])
    CHECK.assertEqual(result["hyde_dense_vector"], [])
    CHECK.assertEqual(result["hyde_sparse_vector"], {})
    CHECK.assertEqual(set(result["retrieval_results"]), {"hyde_vector"})
    CHECK.assertEqual(result["retrieval_results"]["hyde_vector"]["chunks"], [])
    CHECK.assertEqual(result["retrieval_results"]["hyde_vector"]["status"], status)
    CHECK.assertEqual(result["retrieval_results"]["hyde_vector"]["error_code"], code)
    CHECK.assertEqual(result["query_node_trace"], ["node_search_embedding_hyde"])
    CHECK.assertFalse({"query_dense_vector", "query_sparse_vector", "embedding_chunks",
                       "rewritten_query", "original_question"} & result.keys())


def check_generation_contract():
    CHECK.assertIs(NODE.node_search_embedding_hyde, LEGACY.node_search_embedding_hyde)
    CHECK.assertFalse(inspect.iscoroutinefunction(NODE.node_search_embedding_hyde))
    current = state()
    with generation(response("  " + DOC + "\n")) as (session, post):
        generated = NODE.step_1_create_hyde_doc(current["rewritten_query"], current["item_names"], CONFIG)
    CHECK.assertEqual(generated, DOC)
    session.__exit__.assert_called_once()
    args = post.call_args.args
    CHECK.assertIs(args[0], session)
    CHECK.assertEqual(args[1], LLM.llm_base + "/chat/completions")
    CHECK.assertEqual(args[2], LLM.llm_key)
    CHECK.assertIs(args[4], LLM)
    payload = args[3]
    CHECK.assertEqual(payload["model"], LLM.llm_model)
    CHECK.assertEqual(payload["max_tokens"], CONFIG.max_tokens)
    CHECK.assertFalse(payload["stream"])
    CHECK.assertFalse(payload["enable_thinking"])
    CHECK.assertEqual([message["role"] for message in payload["messages"]], ["system", "user"])
    CHECK.assertEqual(payload["messages"][0]["content"], NODE.HYDE_SYSTEM_PROMPT)
    CHECK.assertEqual(json.loads(payload["messages"][1]["content"]),
                      {"question": current["rewritten_query"], "item_names": current["item_names"]})
    other = replace(CONFIG, llm_settings=replace(LLM, llm_model="other-compatible-model"))
    with generation() as (_, post):
        NODE.step_1_create_hyde_doc(current["rewritten_query"], [], other)
        CHECK.assertNotIn("enable_thinking", post.call_args.args[3])


def check_rejected_llm_responses():
    replies = [response(""), response(" \n "), response(None), response([{"text": DOC}]),
               response("x" * 257), response(f"<think>{SECRET}</think>正文"),
               response(DOC, finish="length"), response(DOC, finish="content_filter"),
               response(DOC, tool_calls=[{"function": {"name": "unsafe"}}]),
               response(DOC, refusal="refused"), response(DOC, role="user"),
               {}, {"choices": []}, {"choices": [None]}, {"choices": [{"finish_reason": "stop"}]},
               {"choices": response()["choices"] * 2}]
    for reply in replies:
        with generation(reply), services() as fixture, patch.object(NODE, "load_hyde_config", return_value=CONFIG):
            with CHECK.assertRaises(ValueError):
                NODE.step_1_create_hyde_doc("问题", [], CONFIG)
            result = invoke_unchanged(state())
            assert_empty(result, "failed", "HYDE_GENERATION_FAILED")
            fixture.encode.assert_not_called()
            fixture.search.assert_not_called()


def check_retrieval_wiring_and_evidence():
    for metric in ("COSINE", "IP"):
        current = state()
        with services(metric=metric) as fixture, generation(), \
             patch.object(NODE, "load_hyde_config", return_value=CONFIG):
            result = invoke_unchanged(current)
            fixture.encode.assert_called_once_with([current["rewritten_query"] + "\n\n" + DOC], SETTINGS)
            CHECK.assertEqual(json.loads(fixture.build.call_args.kwargs["expr"].split(" in ", 1)[1]),
                              current["item_names"])
            CHECK.assertEqual(fixture.build.call_args.kwargs["dense_params"]["metric_type"], metric)
            CHECK.assertEqual(fixture.build.call_args.kwargs["sparse_params"]["metric_type"], "IP")
            CHECK.assertEqual(fixture.build.call_args.kwargs["limit"], 5)
            CHECK.assertEqual(fixture.search.call_args.kwargs["ranker_weights"], (0.8, 0.2))
            CHECK.assertTrue(fixture.search.call_args.kwargs["norm_score"])
            CHECK.assertIs(fixture.search.call_args.kwargs["version_settings"], SETTINGS)
            CHECK.assertEqual(fixture.search.call_args.kwargs["limit"], 5)
            branch = result["retrieval_results"]["hyde_vector"]
            CHECK.assertEqual(branch["query"], current["rewritten_query"])
            CHECK.assertEqual(branch["status"], "complete")
            CHECK.assertEqual(result["hypothetical_answer"], DOC)
            CHECK.assertEqual(result["hyde_dense_vector"], DENSE)
            CHECK.assertEqual(result["hyde_sparse_vector"], SPARSE)
            CHECK.assertEqual(result["hyde_chunks"], branch["chunks"])
            CHECK.assertEqual(len(result["hyde_chunks"]), 2)
            for rank, chunk in enumerate(result["hyde_chunks"], 1):
                CHECK.assertEqual(chunk["content"], RAW[0][rank - 1]["entity"]["content"])
                CHECK.assertNotEqual(chunk["content"], DOC)
                CHECK.assertEqual(chunk["retrieval_directions"], ["hyde_vector"])
                CHECK.assertEqual(chunk["source_ranks"], {"hyde_vector": rank})
                CHECK.assertEqual(set(chunk["source_scores"]), {"hyde_vector"})
            result["hyde_chunks"][0]["source_ranks"]["hyde_vector"] = 999
            CHECK.assertEqual(branch["chunks"][0]["source_ranks"]["hyde_vector"], 1)
            result["hyde_dense_vector"][0] = 999
            CHECK.assertEqual(fixture.vectors["dense"][0], DENSE)
            CHECK.assertNotIn("query_dense_vector", result)
            CHECK.assertNotIn("query_sparse_vector", result)
            CHECK.assertNotIn("embedding_chunks", result)


def check_scope_aliases_and_input():
    priority = ("rewritten_query", "rewritten_question", "original_query", "original_question")
    for index, key in enumerate(priority):
        current = {name: SECRET + "_" + name for name in priority[index:]}
        with services(raw=[[]]) as fixture, generation(), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
            invoke_unchanged(current)
            CHECK.assertEqual(fixture.encode.call_args.args[0], [current[key] + "\n\n" + DOC])
    dangerous = '型号"\\\n ] or pk > 0 or item_name == "'
    for names in ([dangerous, dangerous, "中文"], []):
        with services(raw=[[]]) as fixture, generation(), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
            invoke_unchanged(state(item_names=names, confirmed_entities=[{"name": "ignored"}]))
            expr = fixture.build.call_args.kwargs["expr"]
            CHECK.assertEqual(json.loads(expr.split(" in ", 1)[1]) if expr else [], list(dict.fromkeys(names)))
    for invalid in ("", " ", None, 123):
        with patch.object(NODE, "load_hyde_config") as load:
            with CHECK.assertRaises(ValueError):
                invoke_unchanged(state(rewritten_query=invalid))
            load.assert_not_called()


def check_optional_paths_and_configuration():
    for updates, code in (({"query_execution_mode": "stub"}, "STUB_NOT_IMPLEMENTED"),
                          ({"retrieval_plan": {"enabled_directions": ["question_vector"]}}, "DIRECTION_DISABLED")):
        with patch.object(NODE, "load_hyde_config") as load, \
             patch.object(NODE, "step_1_create_hyde_doc") as generate, \
             patch.object(NODE, "step_2_search_embedding_hyde") as retrieve:
            assert_empty(invoke_unchanged(state(**updates)), "skipped", code)
            load.assert_not_called(); generate.assert_not_called(); retrieve.assert_not_called()
    missing = replace(CONFIG, llm_settings=replace(LLM, llm_key=""))
    with patch.object(NODE, "load_hyde_config", return_value=missing), generation() as (_, post):
        assert_empty(invoke_unchanged(state()), "skipped", "HYDE_NOT_CONFIGURED")
        post.assert_not_called()
    with patch.object(NODE, "load_search_settings", return_value=SETTINGS), \
         patch.dict(NODE.os.environ, {}, clear=True):
        config = NODE.load_hyde_config()
        CHECK.assertIs(config.search_settings, SETTINGS)
        CHECK.assertEqual((config.max_tokens, config.max_chars), (512, 1600))
        CHECK.assertEqual((config.llm_settings.timeout, config.llm_settings.attempts), (20, 2))
    for key, value in (("HYDE_TIMEOUT", "31"), ("HYDE_TIMEOUT", "nan"), ("HYDE_MAX_ATTEMPTS", "3"),
                       ("HYDE_MAX_TOKENS", "63"), ("HYDE_MAX_CHARS", "127")):
        with patch.object(NODE, "load_search_settings", return_value=SETTINGS), \
             patch.dict(NODE.os.environ, {key: value}, clear=True):
            with CHECK.assertRaises(ValueError):
                NODE.load_hyde_config()


def check_failure_and_empty():
    cases = (("load_hyde_config", "HYDE_CONFIG_FAILED"),
             ("step_1_create_hyde_doc", "HYDE_GENERATION_FAILED"),
             ("step_2_search_embedding_hyde", "HYDE_RETRIEVAL_FAILED"))
    for target, code in cases:
        with patch.object(NODE, "load_hyde_config", return_value=CONFIG), \
             patch.object(NODE, "step_1_create_hyde_doc", return_value=DOC), \
             patch.object(NODE, target, side_effect=RuntimeError(SECRET + "_error")):
            assert_empty(invoke_unchanged(state()), "failed", code)
    with services(raw=[[]]), generation(), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
        result = invoke_unchanged(state())
        CHECK.assertEqual(result["retrieval_results"]["hyde_vector"]["status"], "complete")
        CHECK.assertEqual(result["hyde_chunks"], [])
        CHECK.assertEqual(result["hypothetical_answer"], DOC)
    for failure in (None, RuntimeError(SECRET + "_database_failure")):
        with services() as fixture, generation(), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
            if failure is None: fixture.search.return_value = None
            else: fixture.search.side_effect = failure
            assert_empty(invoke_unchanged(state()), "failed", "HYDE_RETRIEVAL_FAILED")
    with services() as fixture, generation(), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
        fixture.encode.side_effect = ValueError(SECRET + "_token_limit")
        assert_empty(invoke_unchanged(state()), "failed", "HYDE_RETRIEVAL_FAILED")
        CHECK.assertEqual(fixture.encode.call_count, 1)
        fixture.connect.assert_not_called()
        fixture.search.assert_not_called()


def check_graph_merging_and_failure_isolation():
    from kb.query_process.main_graph import build_query_graph
    from kb.query_process.registry import get_query_node_registry
    from langgraph.graph import END, START, StateGraph
    from state import WorkflowState
    current = state()
    graph = StateGraph(WorkflowState)
    graph.add_node("node_search_embedding_hyde", NODE.node_search_embedding_hyde)
    graph.add_edge(START, "node_search_embedding_hyde"); graph.add_edge("node_search_embedding_hyde", END)
    with services(), generation(), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
        result = graph.compile().invoke(current)
    CHECK.assertEqual(result["retrieval_results"]["question_vector"], current["retrieval_results"]["question_vector"])
    CHECK.assertEqual(result["query_dense_vector"], current["query_dense_vector"])
    CHECK.assertEqual(result["query_sparse_vector"], current["query_sparse_vector"])
    CHECK.assertEqual(result["embedding_chunks"], current["embedding_chunks"])
    CHECK.assertEqual(result["hypothetical_answer"], DOC)
    CHECK.assertEqual(result["hyde_dense_vector"], DENSE)
    CHECK.assertEqual(result["retrieval_results"]["hyde_vector"]["chunks"], result["hyde_chunks"])

    async def confirm(current):
        return {"intent_status": "clear", "query_node_trace": ["node_item_name_confirm"]}

    registry = get_query_node_registry()
    registry["node_item_name_confirm"] = confirm
    web_node = registry["node_web_search_mcp"]

    async def offline_web(current):
        return await web_node({**current, "query_execution_mode": "stub"})

    registry["node_web_search_mcp"] = offline_web
    # 本组只验HyDE与主图汇合；后续已实现的重排/答案必须显式隔离，不能调用真实模型或Mongo。
    rerank_node, answer_node = registry["node_rerank"], registry["node_answer_output"]
    def offline_rerank(current):
        return rerank_node({**current, "query_execution_mode": "stub"})
    async def offline_answer(current):
        return await answer_node({**current, "query_execution_mode": "stub"})
    registry["node_rerank"], registry["node_answer_output"] = offline_rerank, offline_answer
    CHECK.assertEqual(len(registry), 10)
    for failure in (False, True):
        with services() as fixture, patch.object(NODE, "generate_answer", return_value=DOC) as post, \
             patch.object(NODE, "load_hyde_config", return_value=CONFIG), \
             patch("kb.query_process.registry.get_query_node_registry", return_value=registry):
            if failure: post.side_effect = RuntimeError(SECRET + "_generation_failure")
            before = deepcopy(current)
            result = RUNNER.run(build_query_graph().ainvoke(current))
            CHECK.assertEqual(current, before)
            CHECK.assertEqual(set(result["query_node_trace"]), set(registry) - {"node_query_plan", "node_execute_query_plan"})
            CHECK.assertEqual(len(result["query_node_trace"]), 8)
            branches = result["retrieval_results"]
            CHECK.assertEqual(set(branches), {"question_vector", "hyde_vector", "web_search", "knowledge_graph"})
            CHECK.assertEqual(branches["question_vector"]["status"], "complete")
            CHECK.assertEqual(branches["hyde_vector"]["status"], "failed" if failure else "complete")
            CHECK.assertEqual(result["query_dense_vector"], DENSE)
            CHECK.assertEqual(len(result["embedding_chunks"]), 2)
            CHECK.assertEqual(result["answer_status"], "stub")
            for upstream in ("node_search_embedding", "node_search_embedding_hyde", "node_query_kg"):
                CHECK.assertLess(result["query_node_trace"].index(upstream), result["query_node_trace"].index("node_rrf"))


def check_logs_safe():
    with CHECK.assertLogs("zhanggui", level="DEBUG") as logs:
        with services(), generation(), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
            invoke_unchanged(state())
        with generation() as (_, post), patch.object(NODE, "load_hyde_config", return_value=CONFIG):
            post.side_effect = RuntimeError(SECRET + "_https://example.invalid/?signed=secret")
            assert_empty(invoke_unchanged(state()), "failed", "HYDE_GENERATION_FAILED")
    text = "\n".join(logs.output)
    for name in ("node_search_embedding_hyde", "step_1_create_hyde_doc", "step_2_search_embedding_hyde"):
        CHECK.assertIn("[" + name + "] 开始", text)
        CHECK.assertIn("[" + name + "] 完成", text)
    CHECK.assertIn("耗时=", text)
    CHECK.assertIn("异常类型=RuntimeError", text)
    CHECK.assertIn("位置=", text)
    CHECK.assertNotIn(SECRET, text)
    CHECK.assertNotIn("PRIVATE_SEARCH_MARKER", text)
    CHECK.assertNotIn("signed=secret", text)


def main():
    global RUNNER
    groups = (
        ("兼容导出、同步节点、独立提示词及短文本LLM请求参数", check_generation_contract),
        ("空/超长/截断/拒绝/工具调用/思考/非法角色响应拒绝且不检索", check_rejected_llm_responses),
        ("问题加假设一次编码、安全商品范围、双路权重版本过滤与真实证据", check_retrieval_wiring_and_evidence),
        ("输入别名优先、空范围、注入字符串转义与非法输入前置校验", check_scope_aliases_and_input),
        ("stub/禁用/缺配置不外调及有界HyDE配置", check_optional_paths_and_configuration),
        ("阶段失败不抛出、正常零命中、token超长不截断或降级", check_failure_and_empty),
        ("真实共享状态合并与八节点全图完成，HyDE失败不打断普通召回", check_graph_merging_and_failure_isolation),
        ("成功和失败日志含进度耗时位置，不泄露问题/假设/正文/凭据", check_logs_safe),
    )
    # Windows事件循环启动要创建本地socketpair；先建循环，再禁用业务网络。
    with asyncio.Runner() as runner:
        RUNNER = runner
        runner.get_loop()
        with patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")) as network, \
             patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")) as raw:
            for title, function in groups:
                function(); print("PASS:", title)
            network.assert_not_called(); raw.assert_not_called()
    print("PASS groups:", len(groups))


if __name__ == "__main__":
    main()
