"""百炼 MCP 搜索离线契约验证；所有服务边界替换，不读取项目密钥或访问网络。"""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
import importlib
import inspect
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx

HELPER = importlib.import_module("kb.web_search_mcp")
NODE = importlib.import_module("app.query_process.agent.nodes.node_web_search_mcp")
LEGACY = importlib.import_module("kb.query_process.node_web_search_mcp")
CHECK = TestCase()
PRIVATE = "PRIVATE_MCP_TEST"
CONFIG = HELPER.WebSearchConfig(api_key=PRIVATE + "_key", timeout=3)
QUERY = PRIVATE + "_改写后的查询"
PAGE = {"title": PRIVATE + "_标题", "snippet": PRIVATE + "_搜索摘要",
        "url": "https://example.com/manual?a=1", "hostname": "ignored.example.com",
        "images": [PRIVATE + "_image"], "hostlogo": PRIVATE + "_logo"}


def result(pages=None, *, structured=False, payload=None, is_error=False):
    data = {"pages": [deepcopy(PAGE)] if pages is None else pages, "status": 0,
            "request_id": PRIVATE + "_request_id", "tools": PRIVATE + "_metadata"}
    if payload is not None:
        data = payload
    return SimpleNamespace(isError=is_error, structuredContent=data if structured else None,
                           content=[] if structured else [SimpleNamespace(type="text", text=json.dumps(data))])


def state(**updates):
    current = {"task_id": "web-mcp-test", "session_id": "web-mcp-session",
               "rewritten_query": QUERY, "original_question": PRIVATE + "_原始问题",
               "chat_history": [{"role": "user", "content": PRIVATE + "_历史"}],
               "web_chunks": [{"content": PRIVATE + "_旧网页"}],
               "web_search_docs": [{"snippet": PRIVATE + "_旧摘要"}],
               "embedding_chunks": [{"content": PRIVATE + "_本地切片"}],
               "query_dense_vector": [0.2], "query_node_trace": [],
               "retrieval_results": {"question_vector": {
                   "query": QUERY, "chunks": [{"content": "local"}], "status": "complete"}}}
    current.update(updates)
    return current


async def invoke_unchanged(current):
    before = deepcopy(current)
    output = await NODE.node_web_search_mcp(current)
    CHECK.assertEqual(current, before)
    return output


def check_config_and_query():
    with patch.object(HELPER, "load_dotenv") as dotenv, \
         patch.dict(HELPER.os.environ, {"DASHSCOPE_API_KEY": PRIVATE + "_key"}, clear=True):
        config = HELPER.load_web_search_config()
        CHECK.assertEqual(config.api_key, PRIVATE + "_key")
        CHECK.assertEqual(config.url, HELPER.DEFAULT_URL)
        CHECK.assertEqual((config.tool_name, config.timeout, config.max_attempts, config.top_k),
                          ("search_pro", 30, 2, 5))
        dotenv.assert_called_once()
    CHECK.assertNotIn(PRIVATE, repr(CONFIG))
    for updates in ({"url": "http://example.com/mcp"}, {"url": "https://user:pass@example.com/mcp"},
                    {"url": "https://example.com/mcp?key=secret"}, {"url": "https://example.com/mcp#x"},
                    {"api_key": "bad key"}, {"tool_name": " "}, {"timeout": 0},
                    {"timeout": float("nan")}, {"timeout": float("inf")}, {"timeout": 61},
                    {"max_attempts": 0}, {"max_attempts": True}, {"max_attempts": 4},
                    {"top_k": 0}, {"top_k": True}, {"top_k": 11}):
        with CHECK.assertRaises((ValueError, TypeError)):
            replace(CONFIG, **updates)
    CHECK.assertEqual(HELPER.extract_web_query({"rewritten_query": "  " + QUERY + "\n"}), QUERY)
    for current in ({}, {"original_question": QUERY}, {"rewritten_question": QUERY},
                    {"rewritten_query": "", "original_query": QUERY}, {"rewritten_query": " \n "},
                    {"rewritten_query": None}):
        CHECK.assertEqual(HELPER.extract_web_query(current), "")
    for invalid in (123, [], {}):
        with CHECK.assertRaises(ValueError):
            HELPER.extract_web_query({"rewritten_query": invalid})


def check_result_normalization():
    page = {**PAGE, "title": "  " + PAGE["title"] + "  ",
            "snippet": "\n" + PAGE["snippet"] + "\n", "url": "  " + PAGE["url"] + "#part  "}
    second = {**PAGE, "url": "https://example.com/second", "title": "第二条"}
    pages = [page, {**PAGE, "url": PAGE["url"] + "#duplicate"}, None,
             {**PAGE, "url": "javascript:alert(1)"}, {**PAGE, "snippet": ""}, second]
    before = deepcopy(pages)
    for structured in (False, True):
        chunks = HELPER.normalize_web_results(result(pages, structured=structured))
        CHECK.assertEqual(pages, before)
        CHECK.assertEqual(len(chunks), 2)
        CHECK.assertEqual(chunks[0]["file_title"], PAGE["title"])
        CHECK.assertEqual(chunks[0]["content"], PAGE["snippet"])
        CHECK.assertEqual(chunks[0]["source_url"], PAGE["url"] + "#part")
        CHECK.assertEqual(chunks[1]["file_title"], "第二条")
        for chunk, rank in zip(chunks, (1, 6)):
            CHECK.assertEqual(chunk["source_type"], "web")
            CHECK.assertEqual(chunk["retrieval_directions"], ["web_search"])
            CHECK.assertEqual(chunk["source_ranks"], {"web_search": rank})
            CHECK.assertTrue(chunk["evidence_id"].startswith("web:"))
            CHECK.assertFalse({"score", "source_scores", "metadata", "images", "hostlogo"} & chunk.keys())
        CHECK.assertEqual(chunks[0]["evidence_id"], HELPER.normalize_web_results(result())[0]["evidence_id"])
        CHECK.assertEqual(len(HELPER.normalize_web_results(result(pages), top_k=1)), 1)
    CHECK.assertEqual(HELPER.normalize_web_results(result([])), [])
    unsafe = ["file:///etc/passwd", "data:text/html,bad", "https://user:pass@example.com/x",
              "https://example.com:bad/x", "https://example.com/a b", "", "https:///missing-host"]
    CHECK.assertEqual(HELPER.normalize_web_results(result([{**PAGE, "url": url} for url in unsafe])), [])
    CHECK.assertEqual(HELPER.normalize_web_results(result([{**PAGE, "title": " "}])), [])


def check_malformed_responses():
    invalid = [result(is_error=True), result(payload={"pages": "bad"}),
               result(payload={"pages": [], "status": 500}), result([PAGE] * 101),
               SimpleNamespace(isError=False, structuredContent=None, content=[]),
               SimpleNamespace(isError=False, structuredContent=None,
                               content=[SimpleNamespace(type="text", text="not-json")]),
               SimpleNamespace(isError=False, structuredContent=None,
                               content=[SimpleNamespace(type="image", text="ignored")])]
    for reply in invalid:
        with CHECK.assertRaises(ValueError):
            HELPER.normalize_web_results(reply)


async def check_explicit_offline_at_tool(http, session, transport):
    """只替换传输与 MCP 会话，经过真实确认、方向裁剪和搜索适配器。"""
    from app.query_process.tuning import PROFILES, use_query_profile
    from app.query_process.query_execution import build_subquery_state
    from kb.query_process.node_item_name_confirm import node_item_name_confirm

    async def count(profile, question, allowed, *, sub=False):
        session.call_tool.reset_mock()
        ctx = SimpleNamespace(context=SimpleNamespace(history_store=None, allow_web_search=allowed))
        plan = {"enabled_directions":["question_vector","web_search"], "branch_top_k":8}
        reply = dict(intent_status="clear", item_names=["甲"], retrieval_plan=plan)
        with use_query_profile(profile), patch(
                "kb.query_process.node_item_name_confirm.process_dialogue_turn", new=AsyncMock(return_value=reply)), \
                patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
                patch.object(HELPER.httpx, "AsyncClient", return_value=http) as connect, \
                patch.object(HELPER, "streamable_http_client", side_effect=transport), \
                patch.object(HELPER, "ClientSession", return_value=session):
            raw = state(original_question=question, rewritten_query="设备怎样设置")
            updates = await node_item_name_confirm(raw, ctx)
            query = {**raw, **updates}
            if sub:
                query = build_subquery_state(query, dict(id="q1", use_hyde=False, use_web=True,
                                                        item_names=["甲"]), "重写后的子问题")
            await invoke_unchanged(query)
            CHECK.assertIn("web_search", plan["enabled_directions"])
            return connect.call_count, session.call_tool.await_count

    denied = "设备怎样设置？不要联网查"
    observed = {p: await count(p, denied, True) for p in PROFILES}
    CHECK.assertEqual(await count("baseline", "请联网查设备设置", True), (1, 1))
    CHECK.assertEqual(await count("baseline", "请联网查设备设置", False), (0, 0))
    CHECK.assertTrue(all(pair == (0, 0) for pair in observed.values()))
    for profile in PROFILES:
        CHECK.assertEqual(await count(profile, "仅查本地知识库，设备怎样设置", True, sub=True), (0, 0))
        CHECK.assertEqual(await count(profile, "仅限本地，设备怎样设置", True), (0, 0))
    for command in ("禁止访问外网", "不要搜索网页", "只查本地"):
        CHECK.assertEqual(await count("baseline", command + "，设备怎样设置", True), (0, 0))


async def check_mcp_protocol_contract():
    http = MagicMock()
    http.__aenter__ = AsyncMock(return_value=http)
    http.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=False)
    session.initialize = AsyncMock()
    schema = {"type": "object", "properties": {"query": {"type": "string", "minLength": 2,
                                                           "maxLength": 500}},
              "required": ["query"], "additionalProperties": False}
    session.list_tools = AsyncMock(return_value=SimpleNamespace(tools=[
        SimpleNamespace(name="search_pro", inputSchema=schema)]))
    session.call_tool = AsyncMock(return_value=result())
    streams = [object(), object()]
    closed = []

    @asynccontextmanager
    async def transport(*args, **kwargs):
        CHECK.assertEqual(args, (CONFIG.url,))
        CHECK.assertIs(kwargs["http_client"], http)
        try:
            yield (*streams, None)
        finally:
            closed.append(True)

    with patch.object(HELPER.httpx, "AsyncClient", return_value=http) as http_type, \
         patch.object(HELPER, "streamable_http_client", side_effect=transport), \
         patch.object(HELPER, "ClientSession", return_value=session) as session_type:
        actual = await HELPER._call_search_once(QUERY, CONFIG)
    CHECK.assertIs(actual, session.call_tool.return_value)
    CHECK.assertEqual(http_type.call_args.kwargs["headers"], {"Authorization": "Bearer " + CONFIG.api_key})
    CHECK.assertFalse(http_type.call_args.kwargs["follow_redirects"])
    CHECK.assertEqual(session_type.call_args.args, tuple(streams))
    session.initialize.assert_awaited_once()
    session.list_tools.assert_awaited_once()
    session.call_tool.assert_awaited_once_with("search_pro", {"query": QUERY})
    http.__aexit__.assert_awaited_once()
    session.__aexit__.assert_awaited_once()
    CHECK.assertEqual(closed, [True])

    await check_explicit_offline_at_tool(http, session, transport)

    for tools in ([], [SimpleNamespace(name="unexpected", inputSchema=schema)],
                  [SimpleNamespace(name="search_pro", inputSchema={"$ref": "https://example.com/schema"})]):
        session.list_tools.return_value = SimpleNamespace(tools=tools)
        session.call_tool.reset_mock()
        with patch.object(HELPER.httpx, "AsyncClient", return_value=http), \
             patch.object(HELPER, "streamable_http_client", side_effect=transport), \
             patch.object(HELPER, "ClientSession", return_value=session):
            with CHECK.assertRaises(ValueError):
                await HELPER._call_search_once(QUERY, CONFIG)
        session.call_tool.assert_not_awaited()


async def check_retries_deadline_and_cancel():
    with patch.object(HELPER, "_call_search_once", new=AsyncMock(
            side_effect=[httpx.ConnectError(PRIVATE + "_failure"), result()])) as call:
        CHECK.assertEqual(len(await HELPER.search_web_mcp(QUERY, CONFIG)), 1)
        CHECK.assertEqual(call.await_count, 2)
    for error in (ValueError(PRIVATE + "_malformed"), httpx.HTTPStatusError(PRIVATE + "_auth",
                 request=httpx.Request("POST", CONFIG.url), response=httpx.Response(401))):
        with patch.object(HELPER, "_call_search_once", new=AsyncMock(side_effect=error)) as call:
            with CHECK.assertRaises(type(error)):
                await HELPER.search_web_mcp(QUERY, CONFIG)
            CHECK.assertEqual(call.await_count, 1)
    before = set(asyncio.all_tasks())
    started = asyncio.Event()

    async def waiting(*args):
        started.set()
        await asyncio.Event().wait()

    with patch.object(HELPER, "_call_search_once", side_effect=waiting):
        with CHECK.assertRaises(TimeoutError):
            await HELPER.search_web_mcp(QUERY, replace(CONFIG, timeout=1))
        task = asyncio.create_task(HELPER.search_web_mcp(QUERY, CONFIG))
        started.clear()
        await started.wait()
        task.cancel()
        with CHECK.assertRaises(asyncio.CancelledError):
            await task
    CHECK.assertEqual(set(asyncio.all_tasks()) - before, set())
    for query in ("", "a", "a" * 501, None):
        with patch.object(HELPER, "_call_search_once", new=AsyncMock()) as call:
            with CHECK.assertRaises(ValueError):
                await HELPER.search_web_mcp(query, CONFIG)
            call.assert_not_awaited()


async def check_node_success_and_merge():
    CHECK.assertTrue(inspect.iscoroutinefunction(NODE.node_web_search_mcp))
    CHECK.assertIs(NODE.node_web_search_mcp, LEGACY.node_web_search_mcp)
    chunks = HELPER.normalize_web_results(result())
    current = state()
    with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
         patch.object(NODE, "search_web_mcp", new=AsyncMock(return_value=chunks)) as search:
        output = await invoke_unchanged(current)
    search.assert_awaited_once_with(QUERY, CONFIG)
    CHECK.assertEqual(output["web_search_docs"], [{"title": PAGE["title"], "url": PAGE["url"],
                                                  "snippet": PAGE["snippet"]}])
    CHECK.assertEqual(output["web_chunks"], chunks)
    CHECK.assertEqual(output["query_node_trace"], ["node_web_search_mcp"])
    CHECK.assertEqual(set(output["retrieval_results"]), {"web_search"})
    branch = output["retrieval_results"]["web_search"]
    CHECK.assertEqual((branch["query"], branch["status"], branch["chunks"]), (QUERY, "complete", chunks))
    CHECK.assertFalse({"embedding_chunks", "query_dense_vector", "chat_history", "rewritten_query"} & output.keys())
    output["web_chunks"][0]["source_ranks"]["web_search"] = 999
    CHECK.assertEqual(branch["chunks"][0]["source_ranks"]["web_search"], 1)
    CHECK.assertEqual(chunks[0]["source_ranks"]["web_search"], 1)

    from langgraph.graph import END, START, StateGraph
    from state import WorkflowState
    graph = StateGraph(WorkflowState)
    graph.add_node("web", NODE.node_web_search_mcp)
    graph.add_edge(START, "web")
    graph.add_edge("web", END)
    with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
         patch.object(NODE, "search_web_mcp", new=AsyncMock(return_value=chunks)):
        merged = await graph.compile().ainvoke(current)
    CHECK.assertEqual(merged["web_search_docs"], [{"title": PAGE["title"], "url": PAGE["url"],
                                                  "snippet": PAGE["snippet"]}])
    CHECK.assertEqual(merged["web_chunks"], chunks)
    CHECK.assertEqual(merged["retrieval_results"]["question_vector"], current["retrieval_results"]["question_vector"])
    CHECK.assertEqual(merged["embedding_chunks"], current["embedding_chunks"])
    CHECK.assertEqual(merged["query_dense_vector"], current["query_dense_vector"])


async def check_empty_skip_and_failure():
    from state import merge_retrieval_results
    from app.query_process.agent.nodes.node_rerank import merge_documents

    initial = state()
    with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
         patch.object(NODE, "search_web_mcp", new=AsyncMock(return_value=HELPER.normalize_web_results(result()))):
        first = await invoke_unchanged(initial)
    previous = {**initial, **first, "retrieval_results": merge_retrieval_results(
        initial["retrieval_results"], first["retrieval_results"])}
    CHECK.assertEqual(len(merge_documents(previous)), 1)

    async def retry(status, code=None):
        update = await invoke_unchanged(previous)
        CHECK.assertEqual(set(update), {"retrieval_results", "web_chunks", "web_search_docs", "query_node_trace"})
        CHECK.assertEqual(set(update["retrieval_results"]), {"web_search"})
        CHECK.assertEqual(update["query_node_trace"], ["node_web_search_mcp"])
        CHECK.assertEqual(update["web_chunks"], [])
        CHECK.assertEqual(update["web_search_docs"], [])
        branches = merge_retrieval_results(previous["retrieval_results"], update["retrieval_results"])
        CHECK.assertEqual(branches["question_vector"], initial["retrieval_results"]["question_vector"])
        branch = branches["web_search"]
        CHECK.assertEqual((branch["status"], branch.get("error_code"), branch["chunks"]), (status, code, []))
        CHECK.assertEqual(merge_documents({**previous, **update, "retrieval_results": branches}), [])
        CHECK.assertEqual(len(merge_documents(previous)), 1)

    for current in ({"original_question": QUERY}, {"rewritten_question": QUERY},
                    state(rewritten_query=""), state(rewritten_query=" \n ")):
        with patch.object(NODE, "load_web_search_config") as load, \
             patch.object(NODE, "search_web_mcp", new=AsyncMock()) as search:
            CHECK.assertEqual(await invoke_unchanged(current), {})
            load.assert_not_called()
            search.assert_not_awaited()
    for updates, code in (({"query_execution_mode": "stub"}, "STUB_NOT_IMPLEMENTED"),
                          ({"retrieval_plan": {"enabled_directions": ["question_vector"]}}, "DIRECTION_DISABLED")):
        with patch.object(NODE, "load_web_search_config") as load, \
             patch.object(NODE, "search_web_mcp", new=AsyncMock()) as search:
            output = await invoke_unchanged(state(**updates))
            CHECK.assertEqual(output["retrieval_results"]["web_search"]["status"], "skipped")
            CHECK.assertEqual(output["retrieval_results"]["web_search"]["error_code"], code)
            CHECK.assertEqual(output["retrieval_results"]["web_search"]["chunks"], [])
            load.assert_not_called()
            search.assert_not_awaited()
    with patch.object(NODE, "load_web_search_config", return_value=replace(CONFIG, api_key="")), \
         patch.object(NODE, "search_web_mcp", new=AsyncMock()) as search:
        await retry("skipped", "MISSING_CONFIG")
        search.assert_not_awaited()
    for return_value, failure in (([], None), (None, RuntimeError(PRIVATE + "_response"))):
        with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
             patch.object(NODE, "search_web_mcp", new=AsyncMock(return_value=return_value, side_effect=failure)):
            if failure:
                await retry("failed", "SEARCH_FAILED")
            else:
                await retry("complete")
    with patch.object(NODE, "load_web_search_config", side_effect=ValueError(PRIVATE + "_config")):
        await retry("failed", "CONFIG_FAILED")
    with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
         patch.object(NODE, "search_web_mcp", new=AsyncMock(side_effect=asyncio.CancelledError)):
        with CHECK.assertRaises(asyncio.CancelledError):
            await invoke_unchanged(state())
    with CHECK.assertRaises(RuntimeError):
        NODE.node_web_search_mcp_sync(state())


async def check_safe_logs():
    with CHECK.assertLogs("zhanggui", level="DEBUG") as logs:
        chunks = HELPER.normalize_web_results(result())
        with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
             patch.object(NODE, "search_web_mcp", new=AsyncMock(return_value=chunks)):
            await invoke_unchanged(state())
        with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
             patch.object(NODE, "search_web_mcp", new=AsyncMock(side_effect=RuntimeError(
                 PRIVATE + "_https://example.com/?signed=secret"))):
            await invoke_unchanged(state())
    text = "\n".join(logs.output)
    CHECK.assertIn("[node_web_search_mcp] 开始", text)
    CHECK.assertIn("[node_web_search_mcp] 完成", text)
    CHECK.assertIn("耗时=", text)
    CHECK.assertIn("结果数=", text)
    CHECK.assertIn("异常类型=RuntimeError", text)
    CHECK.assertIn("位置=", text)
    CHECK.assertNotIn(PRIVATE, text)
    CHECK.assertNotIn("signed=secret", text)


def check_sync_entry():
    """同步包装器实际创建循环；服务边界替换，避免Windows socketpair被禁网守卫拦截。"""
    chunks = HELPER.normalize_web_results(result())
    current, before = state(), state()
    with patch.object(NODE, "load_web_search_config", return_value=CONFIG), \
         patch.object(NODE, "search_web_mcp", new=AsyncMock(return_value=chunks)) as search:
        output = NODE.node_web_search_mcp_sync(current)
    search.assert_awaited_once_with(QUERY, CONFIG)
    CHECK.assertEqual(current, before)
    CHECK.assertEqual(output["web_search_docs"], [{"title": PAGE["title"], "url": PAGE["url"],
                                                  "snippet": PAGE["snippet"]}])


def main():
    groups = (("配置约束、密钥不进repr、只读取rewritten_query", check_config_and_query),
              ("JSON/结构化结果清洗、去重、排名、无效链接及独立证据", check_result_normalization),
              ("工具失败、服务失败与非法响应拒绝", check_malformed_responses),
              ("MCP握手、工具发现、schema校验、只发送query及资源关闭", check_mcp_protocol_contract),
              ("有界重试、认证不重试、总超时与取消清理", check_retries_deadline_and_cancel),
              ("异步兼容入口、web_search_docs及真实LangGraph局部合并", check_node_success_and_merge),
              ("无问题跳过，重试零命中、缺配置与失败清空旧证据、stub禁外调、取消透传与同步保护", check_empty_skip_and_failure),
              ("节点进度日志完整且正文、密钥与异常URL不进入日志", check_safe_logs))
    check_sync_entry()
    print("PASS: 普通同步脚本入口真实运行异步节点并返回搜索结果")
    # Windows循环初始化需要本地socketpair；先建立事件循环，再封锁业务网络。
    with asyncio.Runner() as runner:
        runner.get_loop()
        with patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")) as connect, \
             patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")) as raw:
            for title, function in groups:
                if inspect.iscoroutinefunction(function):
                    runner.run(function())
                else:
                    function()
                print("PASS:", title)
            connect.assert_not_called()
            raw.assert_not_called()
    print("PASS groups:", len(groups) + 1)


if __name__ == "__main__":
    main()
