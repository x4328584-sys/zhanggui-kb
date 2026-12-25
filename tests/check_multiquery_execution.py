"""离线验证真实编排、跨子题隔离、依赖证据、失败降级与 SSE 收口。"""
import asyncio
from contextvars import ContextVar
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.query_process import query_execution as execution
from kb.query_process.main_graph import build_query_graph
from kb.query_process.registry import get_query_node_registry
from kb.web.query_runner import run_query_graph, normalize_subquery_progress
from app.query_process.api.query_service import QueryService, _Query

CHECK = TestCase()


def task(sid, depends=None):
    topic = {"q1": "接口", "q2": "底座", "q3": "故障"}[sid]
    return {"id": sid, "query": f"产品A的PRIVATE_{topic}如何配置？", "item_names": ["产品A"],
            "depends_on": depends or [], "use_hyde": False, "use_web": False}


def state(tasks=None):
    tasks = tasks or [task("q1"), task("q2")]
    return {"task_id": "multiquery-offline", "session_id": "multiquery-session",
            "original_query": "产品A有哪些接口，如何安装底座？", "rewritten_query": "产品A有哪些接口，如何安装底座？",
            "item_names": ["产品A"], "query_execution_mode": "live", "intent_status": "clear",
            "query_plan": {"mode": "sequential" if any(t["depends_on"] for t in tasks) else "parallel", "subqueries": tasks},
            "retrieval_plan": {"enabled_directions": ["question_vector", "hyde_vector", "web_search"]}}


def doc(pk=1):
    return {"pk": pk, "chunk_id": pk, "doc_id": pk, "collection_name": "fixture",
            "import_version": "v1", "evidence_id": f"milvus:{pk}", "source": "local", "source_type": "milvus",
            "item_name": "产品A", "title": "fixture", "file_title": "fixture", "text": "产品A支持协议P。",
            "content": "产品A支持协议P。", "rerank_score": .9, "score": .9}


async def parallel_checks():
    active, maximum, seen = 0, 0, []

    async def retrieve(parent, child, query):
        nonlocal active, maximum
        active += 1
        maximum = max(active, maximum)
        seen.append(child["id"])
        await asyncio.sleep(.03)
        active -= 1
        if child["id"] == "q2":
            raise RuntimeError("PRIVATE_FAIL")
        return {"docs": [doc(int(child["id"][1:]))]}

    current = state([task("q1"), task("q2"), task("q3")])
    before, events = deepcopy(current), []
    async def emit(kind, data):
        events.append((kind, deepcopy(data)))
    with CHECK.assertLogs("zhanggui", level="INFO") as logs, patch.object(execution, "retrieve_subquery", retrieve):
        result = await execution.execute_query_plan(current, emit)
    CHECK.assertEqual(current, before)
    CHECK.assertEqual(maximum, 2)
    CHECK.assertEqual(set(seen), {"q1", "q2", "q3"})
    CHECK.assertEqual(result["subquery_results"]["q2"]["status"], "failed")
    CHECK.assertEqual(result["evidence_coverage"], {"q1": "supported", "q2": "failed", "q3": "supported"})
    CHECK.assertEqual(len(result["reranked_docs"]), 2)
    CHECK.assertTrue(all(kind == "progress" for kind, _ in events))
    CHECK.assertEqual(events[-1][1]["completed_subqueries"], 3)
    CHECK.assertNotIn("PRIVATE_", "\n".join(logs.output) + str(events))


async def isolation_checks():
    parent = state()
    parent.update(embedding_chunks=[{"content": "PRIVATE_OLD"}], reranked_docs=[{"content": "PRIVATE_OLD"}],
                  chat_history=[{"role": "user", "content": "PRIVATE_HISTORY"}])
    calls = []
    def search(local):
        CHECK.assertNotIn("PRIVATE_OLD", str(local))
        CHECK.assertEqual(local["chat_history"], [])
        calls.append(local["rewritten_query"])
        row = doc(1 if "接口" in local["rewritten_query"] else 2)
        return {"embedding_chunks": [row], "retrieval_results": {"question_vector": {
            "query": local["rewritten_query"], "chunks": [row], "status": "complete"}}}
    def rrf(local):
        return {"rrf_chunks": deepcopy(local["embedding_chunks"])}
    def rerank(local):
        return {"reranked_docs": deepcopy(local["rrf_chunks"])}
    before = deepcopy(parent)
    with patch.object(execution, "node_search_embedding", search), patch.object(execution, "node_rrf", rrf), \
         patch.object(execution, "node_rerank", rerank):
        result = await execution.execute_query_plan(parent)
    CHECK.assertEqual(parent, before)
    CHECK.assertEqual(len(set(calls)), 2)
    CHECK.assertEqual(result["subquery_results"]["q1"]["docs"][0]["pk"], 1)
    CHECK.assertEqual(result["subquery_results"]["q2"]["docs"][0]["pk"], 2)


async def dependency_checks():
    order, inputs = [], []
    async def retrieve(parent, child, query):
        order.append(child["id"])
        inputs.append(query)
        return {"docs": [doc(int(child["id"][1:]))]}
    async def llm(*args, **kwargs):
        return json.dumps({"sufficient": True, "snippet_ids": ["s1"]})
    current = state([task("q1"), task("q2", ["q1"])])
    with patch.object(execution, "retrieve_subquery", retrieve), patch.object(execution, "generate_answer", llm), \
         patch("app.query_process.query_planning.load_query_plan_config", return_value=SimpleNamespace(timeout=2)):
        result = await execution.execute_query_plan(current)
    CHECK.assertEqual(order, ["q1", "q2"])
    CHECK.assertIn("产品A支持协议P。", inputs[1])
    CHECK.assertEqual(result["query_round"], 2)
    CHECK.assertEqual(result["subquery_results"]["q2"]["dependency_evidence_ids"], ["milvus:1"])
    async def empty(parent, child, query):
        CHECK.assertEqual(child["id"], "q1")
        return {"docs": []}
    with patch.object(execution, "retrieve_subquery", empty), patch.object(execution, "generate_answer") as model:
        blocked = await execution.execute_query_plan(current)
    CHECK.assertEqual(blocked["subquery_results"]["q2"]["status"], "blocked")
    model.assert_not_called()
    invalid = {"sufficient": True, "quotes": [{"subquery_id": "q1", "evidence_id": "milvus:1", "quote": "编造的协议名称"}]}
    with CHECK.assertRaises(ValueError):
        execution.validate_dependency_quotes(invalid, {("q1", "milvus:1"): "产品A支持协议P。"}, ["q1"])
    snippets = execution.build_dependency_snippets([{"subquery_id": "q1", "evidence_id": "milvus:1", "text": "VGA"}])
    quotes = execution.validate_dependency_selection({"sufficient": True, "snippet_ids": ["s1"]},
        snippets, {("q1", "milvus:1"): "VGA"}, ["q1"])
    CHECK.assertEqual(quotes[0]["quote"], "VGA")
    with CHECK.assertRaises(ValueError):
        execution.validate_dependency_selection({"sufficient": True, "snippet_ids": ["s999"]},
            snippets, {("q1", "milvus:1"): "VGA"}, ["q1"])


def merge_checks():
    tasks = [task("q1"), task("q2"), task("q3")]
    results = {child["id"]: {"status": "complete", "docs": [doc(1), doc(10 + i)]}
               for i, child in enumerate(tasks)}
    docs, coverage = execution.merge_subquery_evidence(tasks, results)
    CHECK.assertEqual(len(docs), 4)
    CHECK.assertEqual(docs[0]["covered_subquery_ids"], ["q1", "q2", "q3"])
    CHECK.assertEqual(set(docs[0]["subquery_scores"]), {"q1", "q2", "q3"})
    results["q1"]["docs"] = [doc(i) for i in range(30)]
    docs, _ = execution.merge_subquery_evidence(tasks, results)
    CHECK.assertEqual(len(docs), 10)
    CHECK.assertTrue(any("q2" in row["covered_subquery_ids"] for row in docs))
    CHECK.assertTrue(any("q3" in row["covered_subquery_ids"] for row in docs))
    # 同一网页不同片段不能以第一段替换第二题的真实证据。
    first = {**doc(), "source": "web", "source_type": "web", "url": "https://example.com/manual", "text": "接口说明", "evidence_id": "web:a"}
    second = {**first, "text": "安装步骤", "evidence_id": "web:b"}
    web_results = {"q1": {"status": "complete", "docs": [first]},
                   "q2": {"status": "complete", "docs": [second]},
                   "q3": {"status": "complete", "docs": [first]}}
    web_docs, _ = execution.merge_subquery_evidence(tasks, web_results)
    CHECK.assertEqual(len(web_docs), 2)
    CHECK.assertEqual(web_docs[0]["covered_subquery_ids"], ["q1", "q3"])
    CHECK.assertEqual(web_docs[1]["covered_subquery_ids"], ["q2"])


async def graph_checks():
    current = state()
    async def confirm(s):
        return {"intent_status": "clear", "rewritten_query": s["original_query"], "item_names": ["产品A"],
                "query_node_trace": ["node_item_name_confirm"]}
    async def planner(s):
        return {"query_plan": deepcopy(current["query_plan"]), "query_node_trace": ["node_query_plan"]}
    async def answer(s):
        CHECK.assertEqual(len(s["subquery_results"]), 2)
        CHECK.assertEqual(s["original_query"], current["original_query"])
        return {"answer": "测试回答", "answer_status": "generated", "answer_citations": [],
                "query_node_trace": ["node_answer_output"]}
    async def retrieve(*args):
        return {"docs": [doc()]}
    registry = get_query_node_registry()
    registry.update(node_item_name_confirm=confirm, node_query_plan=planner, node_answer_output=answer)
    events = []
    async def emit(kind, data):
        events.append((kind, data))
    with patch("kb.query_process.registry.get_query_node_registry", return_value=registry), \
         patch.object(execution, "retrieve_subquery", retrieve):
        result = await run_query_graph(current, emit)
    CHECK.assertEqual(result["status"], "completed")
    CHECK.assertEqual(result["done_list"], ["node_item_name_confirm", "node_query_plan", "node_execute_query_plan", "node_answer_output"])
    subevents = [data for kind, data in events if data.get("subquery_id")]
    CHECK.assertTrue(subevents)
    CHECK.assertTrue(all("node_execute_query_plan" not in data["done_list"] for data in subevents))
    CHECK.assertEqual(events[-1][1]["percent"], 100)
    CHECK.assertEqual(events[-1][1]["total"], 4)
    CHECK.assertEqual(sum(1 for kind, _ in events if kind == "final"), 0)  # 服务层唯一收口


async def progress_checks():
    data = {"node": "node_execute_query_plan", "subquery_id": "q1", "step_id": "q1", "stage": "complete",
            "status": "completed", "completed_subqueries": 1, "total_subqueries": 2, "round": 1, "secret": "PRIVATE"}
    CHECK.assertNotIn("secret", normalize_subquery_progress(data))
    service = QueryService(execution_mode="stub")
    query = _Query(query_id="fixture", stream=True)
    query.running_list = ["node_execute_query_plan"]
    await service._emit("fixture", query, "progress", normalize_subquery_progress(data))
    CHECK.assertEqual(query.done_list, [])
    CHECK.assertEqual(query.running_list, ["node_execute_query_plan"])


async def cancellation_checks():
    entered, stopped = asyncio.Event(), asyncio.Event()
    async def retrieve(*args):
        entered.set()
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()
    with patch.object(execution, "retrieve_subquery", retrieve):
        running = asyncio.create_task(execution.execute_query_plan(state()))
        await entered.wait()
        running.cancel()
        with CHECK.assertRaises(asyncio.CancelledError):
            await running
        CHECK.assertTrue(stopped.is_set())


async def deadline_checks():
    stopped = asyncio.Event()
    async def retrieve(parent, child, query):
        if child["id"] == "q1":
            return {"docs": [doc()]}
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()
    events = []
    async def emit(kind, data):
        events.append(data)
    with patch.dict(os.environ, {"QUERY_PLAN_EXECUTION_TIMEOUT": "5"}), \
         patch.object(execution, "retrieve_subquery", retrieve):
        result = await execution.execute_query_plan(state(), emit)
    CHECK.assertTrue(stopped.is_set())
    CHECK.assertEqual(result["subquery_results"]["q1"]["status"], "complete")
    CHECK.assertEqual(result["subquery_results"]["q2"]["error_code"], "EXECUTION_BUDGET_EXHAUSTED")
    CHECK.assertEqual(result["evidence_coverage"], {"q1": "supported", "q2": "failed"})
    CHECK.assertEqual(events[-1]["completed_subqueries"], 2)


async def logging_context_checks():
    query_context = ContextVar("test_query_context", default="unset")
    async def run(value):
        token = query_context.set(value)
        try:
            return await execution._sync(query_context.get)
        finally:
            query_context.reset(token)
    CHECK.assertEqual(await asyncio.gather(run("query-one"), run("query-two")), ["query-one", "query-two"])
    CHECK.assertEqual(query_context.get(), "unset")


async def main():
    checks = [parallel_checks, isolation_checks, dependency_checks, graph_checks, progress_checks, cancellation_checks, deadline_checks, logging_context_checks]
    merge_checks()
    for function in checks:
        await function()
        print("PASS:", function.__name__)
    print("PASS groups:", len(checks) + 1)


if __name__ == "__main__":
    asyncio.run(main())
