"""多题答案离线回归：来源隔离、上下文覆盖、依赖缺口与单次交付。"""

from copy import deepcopy
import importlib
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
NODE = importlib.import_module("app.query_process.agent.nodes.node_answer_output")
PRIVATE = "PRIVATE_MULTIQUERY_ANSWER"


def task(qid, query=None, depends_on=None):
    return {"id": qid, "query": query or f"B3-241H 的{qid}操作方式？",
            "item_names": ["B3-241H"], "depends_on": depends_on or []}


def document(identity, qids, *, source="local", score=0.9, text=None, scores=None):
    row = {"evidence_id": identity, "text": text or PRIVATE + "_资料正文",
           "title": PRIVATE + "_资料标题", "item_name": "B3-241H",
           "source": source, "source_type": "web" if source == "web" else "milvus",
           "rerank_score": score, "score": score,
           "covered_subquery_ids": list(qids),
           "subquery_scores": scores if scores is not None else {qid: score for qid in qids}}
    if source == "web":
        row["url"] = "https://example.invalid/" + identity
    return row


def state(rows=None, tasks=None, results=None, **updates):
    tasks = tasks or [task("q1"), task("q2")]
    rows = rows if rows is not None else [document("manual-1", ["q1"]), document("manual-2", ["q2"])]
    value = {"session_id": "multiquery-answer-offline", "task_id": "multiquery-answer-test",
             "original_query": PRIVATE + "_原始复杂问题", "rewritten_query": PRIVATE + "_独立复杂问题",
             "item_names": ["B3-241H"], "is_stream": False, "chat_history": [],
             "query_plan": {"mode": "parallel", "subqueries": tasks}, "reranked_docs": rows,
             "subquery_results": results if results is not None else {
                 item["id"]: {"id": item["id"], "query": item["query"], "item_names": item["item_names"],
                              "status": "complete", "docs": [], "depends_on": item["depends_on"],
                              "dependency_evidence_ids": []} for item in tasks}}
    value.update(updates)
    return value


class OfflineOnly:
    def setUp(self):
        # Windows asyncio 创建事件循环时需要本机 socketpair；循环建立后才拦截业务联网。
        for target, name in ((socket, "create_connection"), (socket.socket, "connect")):
            guard = patch.object(target, name, side_effect=AssertionError("Network forbidden"))
            guard.start()
            self.addCleanup(guard.stop)


class MultiqueryDocuments(OfflineOnly, unittest.TestCase):
    def test_web_snippets_keep_their_own_numbers_and_coverage(self):
        from app.query_process.agent.nodes.node_rerank import merge_documents
        from app.query_process.query_execution import merge_subquery_evidence
        from kb.web_search_mcp import normalize_web_results

        def chunks(*texts):
            pages = [{"url": "https://example.invalid/manual", "title": "手册", "snippet": t} for t in texts]
            return normalize_web_results(SimpleNamespace(isError=False, structuredContent={"pages": pages}))

        tasks = [task("q1"), task("q2")]
        for second, budget, numbers in (("安装附件", 100, [[1], [2]]), ("安装步骤", 100, [[1], [1]]),
                                        ("安装附件", 2, [[1], [2]]), ("安装附件", 1, [[1], []])):
            with self.subTest(budget=budget, shared=second == "安装步骤"):
                docs = [merge_documents({"web_chunks": chunks(t)})[0] for t in ("安装步骤", second)]
                results = {q["id"]: {"status": "complete", "docs": [{**d, "rerank_score": 0.92}]}
                           for q, d in zip(tasks, docs)}
                merged, _ = merge_subquery_evidence(tasks, results)
                initial = state(rows=merged, retrieval_plan={"context_max_chars": budget})
                before = deepcopy(initial)
                final = NODE.select_answer_documents(initial)
                coverage = NODE.build_multiquery_evidence(initial, final)
                self.assertEqual([c["evidence_numbers"] for c in coverage], numbers)
                self.assertEqual(coverage[1]["coverage"], "supported" if numbers[1] else "missing")
                self.assertEqual(len(NODE.build_answer_citations(final)), len(set(sum(numbers, []))))
                self.assertEqual(initial, before)
        self.assertEqual(len(chunks("安装步骤", "安装附件", "安装步骤")), 2)

    def test_legacy_web_ids_cannot_merge_distinct_snippets(self):
        for identity in ("shared", ""):
            initial = state(rows=[document(identity, ["q1"], source="web", text="安装甲"),
                                  document(identity, ["q2"], source="web", text="安装乙")],
                            retrieval_plan={"context_max_chars": 2})
            docs = NODE.select_answer_documents(initial)
            self.assertEqual([d["covered_subquery_ids"] for d in docs], [["q1"], ["q2"]])
            self.assertEqual(len({d["evidence_id"] for d in docs}), 2)

    def test_legacy_dependency_follows_the_correct_renumbered_snippet(self):
        initial = state(tasks=[task("q1"), task("q2"), task("q3", depends_on=["q2"])],
                        rows=[document("old", ["q1"], source="web", text="安装甲"),
                              document("old", ["q2"], source="web", text="安装乙"), document("local", ["q3"])])
        initial["subquery_results"]["q3"].update(
            dependency_evidence_ids=["old"],
            dependency_quotes=[{"subquery_id": "q2", "evidence_id": "old", "quote": "安装乙"}])
        coverage = NODE.build_multiquery_evidence(initial, NODE.select_answer_documents(initial))
        self.assertEqual(coverage[2]["coverage"], "supported")
        self.assertEqual(coverage[2]["dependency_evidence_numbers"], [2])
        initial["retrieval_plan"] = {"context_max_chars": 6}
        self.assertEqual(NODE.build_multiquery_evidence(
            initial, NODE.select_answer_documents(initial))[2]["coverage"], "missing")

    def test_dependency_cannot_borrow_a_quote_from_another_question(self):
        initial = state(tasks=[task("q1"), task("q2", depends_on=["q1"])],
                        rows=[document("shared", ["q2"], source="web", text="安装步骤")])
        initial["subquery_results"]["q2"].update(
            dependency_evidence_ids=["shared"],
            dependency_quotes=[{"subquery_id": "q1", "evidence_id": "shared", "quote": "安装"}])
        coverage = NODE.build_multiquery_evidence(initial, NODE.select_answer_documents(initial))
        self.assertEqual(coverage[1]["coverage"], "missing")
        self.assertEqual(coverage[1]["dependency_evidence_numbers"], [])

    def test_sources_are_selected_per_question(self):
        initial = state(rows=[document("manual-q1", ["q1"]), document("web-q1", ["q1"], source="web"),
                              document("web-q2", ["q2"], source="web")])
        before = deepcopy(initial)
        docs = NODE.select_answer_documents(initial)
        self.assertEqual([doc["evidence_id"] for doc in docs], ["manual-q1", "web-q2"])
        prompt = json.loads(NODE.build_answer_prompt(initial, docs)[1]["content"])
        self.assertEqual(prompt["evidence_policy"]["mode"], "per_subquestion")
        self.assertEqual([row["source_policy"] for row in prompt["subquestions"]], ["local_first", "web_only"])
        self.assertEqual([row["evidence_numbers"] for row in prompt["subquestions"]], [[1], [2]])
        self.assertEqual(initial, before)

    def test_shared_document_uses_each_question_score(self):
        shared = document("manual-shared", ["q1", "q2"], scores={"q1": 0.99, "q2": 0.2})
        initial = state(rows=[shared, document("web-q2", ["q2"], source="web")])
        docs = NODE.select_answer_documents(initial)
        self.assertEqual(len(docs), 2)
        self.assertEqual(docs[0]["covered_subquery_ids"], ["q1", "q2"])
        self.assertEqual(docs[0]["subquery_scores"], {"q1": 0.99, "q2": 0.2})
        self.assertEqual(docs[1]["evidence_id"], "web-q2")

    def test_absent_question_score_cannot_inherit_strong_global_score(self):
        shared = document("manual-shared", ["q1", "q2"], scores={"q1": 0.99})
        docs = NODE.select_answer_documents(state(rows=[shared, document("web-q2", ["q2"], source="web")]))
        self.assertEqual(len(docs), 2)
        self.assertIsNone(docs[0]["subquery_scores"]["q2"])

    def test_budget_is_shared_and_context_deduplicated(self):
        initial = state(rows=[document("manual-q1", ["q1"], text="甲" * 8000),
                              document("manual-q2", ["q2"], text="乙" * 8000)],
                        retrieval_plan={"context_max_chars": 600})
        docs = NODE.select_answer_documents(initial)
        self.assertEqual([len(doc["text"]) for doc in docs], [300, 300])
        self.assertTrue(all(doc["context_truncated"] for doc in docs))
        same = state(rows=[document("shared", ["q1", "q2"], text="同" * 8000)],
                     retrieval_plan={"context_max_chars": 601})
        docs = NODE.select_answer_documents(same)
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["covered_subquery_ids"], ["q1", "q2"])
        self.assertLessEqual(sum(len(row["text"]) for row in docs), 601)
        coverage = NODE.build_multiquery_evidence(same, docs)
        self.assertEqual([row["evidence_numbers"] for row in coverage], [[1], [1]])

    def test_coverage_is_recomputed_after_actual_context_budget(self):
        initial = state(retrieval_plan={"context_max_chars": 1},
                        evidence_coverage={"q1": "supported", "q2": "supported"})
        docs = NODE.select_answer_documents(initial)
        coverage = NODE.build_multiquery_evidence(initial, docs)
        self.assertEqual([row["coverage"] for row in coverage], ["supported", "missing"])
        self.assertEqual(coverage[0]["answerability"], "verify_from_evidence")
        self.assertTrue(coverage[0]["context_truncated"])
        self.assertEqual(coverage[1]["citation_markers"], [])

    def test_unrelated_question_does_not_inherit_evidence(self):
        initial = state(rows=[document("only-q1", ["q1"]), document("unassigned", [])])
        docs = NODE.select_answer_documents(initial)
        coverage = NODE.build_multiquery_evidence(initial, docs)
        self.assertEqual([row["coverage"] for row in coverage], ["supported", "missing"])
        self.assertEqual(len(docs), 1)
        self.assertNotIn("unassigned", json.dumps(NODE.build_answer_prompt(initial, docs)))

    def test_failed_and_blocked_tasks_cannot_use_stale_rows(self):
        initial = state(tasks=[task("q1"), task("q2"), task("q3")], rows=[
            document("q1-doc", ["q1"]), document("q2-stale", ["q2"]), document("q3-stale", ["q3"])])
        initial["subquery_results"]["q2"]["status"] = "failed"
        initial["subquery_results"]["q3"]["status"] = "blocked"
        docs = NODE.select_answer_documents(initial)
        self.assertEqual(len(docs), 1)
        self.assertEqual([row["coverage"] for row in NODE.build_multiquery_evidence(initial, docs)],
                         ["supported", "failed", "blocked"])

    def test_dependency_must_have_a_real_context_citation(self):
        initial = state(tasks=[task("q1"), task("q2", depends_on=["q1"])])
        initial["query_plan"]["mode"] = "sequential"
        initial["subquery_results"]["q2"]["dependency_evidence_ids"] = ["manual-1"]
        initial["subquery_results"]["q2"]["dependency_quotes"] = [
            {"subquery_id": "q1", "evidence_id": "manual-1", "quote": PRIVATE}]
        docs = NODE.select_answer_documents(initial)
        evidence = NODE.build_multiquery_evidence(initial, docs)
        self.assertEqual(evidence[1]["coverage"], "supported")
        self.assertEqual(evidence[1]["dependency_evidence_numbers"], [1])
        initial["subquery_results"]["q2"]["dependency_evidence_ids"].append("omitted-dependency")
        evidence = NODE.build_multiquery_evidence(initial, docs)
        self.assertEqual(evidence[1]["coverage"], "missing")
        self.assertEqual(evidence[1]["missing_dependency_evidence_count"], 1)
        self.assertNotIn("omitted-dependency", json.dumps(NODE.build_answer_prompt(initial, docs)))

    def test_dependency_quote_must_survive_context_truncation(self):
        initial = state(tasks=[task("q1"), task("q2", depends_on=["q1"])],
                        rows=[document("manual-1", ["q1"], text="开头说明" * 40 + "已核验的协议名称"),
                              document("manual-2", ["q2"])],
                        retrieval_plan={"context_max_chars": 100})
        result = initial["subquery_results"]["q2"]
        result["dependency_evidence_ids"] = ["manual-1"]
        result["dependency_quotes"] = [{"subquery_id": "q1", "evidence_id": "manual-1",
                                        "quote": "已核验的协议名称"}]
        docs = NODE.select_answer_documents(initial)
        self.assertIn("manual-1", [row["evidence_id"] for row in docs])
        coverage = NODE.build_multiquery_evidence(initial, docs)
        self.assertEqual(coverage[1]["missing_dependency_evidence_count"], 0)
        self.assertEqual(coverage[1]["missing_dependency_quote_count"], 1)
        self.assertEqual(coverage[1]["coverage"], "missing")
        self.assertEqual(coverage[1]["dependency_evidence_numbers"], [])

    def test_dependency_without_verified_quotes_is_missing(self):
        initial = state(tasks=[task("q1"), task("q2", depends_on=["q1"])])
        initial["subquery_results"]["q2"]["dependency_evidence_ids"] = ["manual-1"]
        docs = NODE.select_answer_documents(initial)
        coverage = NODE.build_multiquery_evidence(initial, docs)
        self.assertEqual(coverage[1]["coverage"], "missing")
        self.assertGreater(coverage[1]["missing_dependency_quote_count"], 0)

    def test_short_verified_dependency_quotes_are_valid(self):
        # 前序已核验的短接口名／单字符条件不能因答案层的不同长度约束被拒绝。
        for quote in ("VGA", "有"):
            with self.subTest(quote=quote):
                initial = state(tasks=[task("q1"), task("q2", depends_on=["q1"])],
                                rows=[document("manual-1", ["q1"], text="已核验原文：" + quote),
                                      document("manual-2", ["q2"])])
                result = initial["subquery_results"]["q2"]
                result["dependency_evidence_ids"] = ["manual-1"]
                result["dependency_quotes"] = [
                    {"subquery_id": "q1", "evidence_id": "manual-1", "quote": quote}]
                coverage = NODE.build_multiquery_evidence(initial, NODE.select_answer_documents(initial))
                self.assertEqual(coverage[1]["coverage"], "supported")
                self.assertEqual(coverage[1]["missing_dependency_quote_count"], 0)
                self.assertEqual(coverage[1]["dependency_evidence_numbers"], [1])
        for invalid in ("", "   ", "字" * 401):
            with self.subTest(invalid_length=len(invalid)):
                initial["subquery_results"]["q2"]["dependency_quotes"][0]["quote"] = invalid
                with self.assertRaises(ValueError):
                    NODE.build_multiquery_evidence(initial, NODE.select_answer_documents(initial))

    def test_every_bound_dependency_quote_must_survive(self):
        initial = state(tasks=[task("q1"), task("q2", depends_on=["q1"])],
                        rows=[document("manual-1", ["q1"], text="第一条有效协议资料"), document("manual-2", ["q2"])])
        result = initial["subquery_results"]["q2"]
        result["dependency_evidence_ids"] = ["manual-1"]
        result["dependency_quotes"] = [
            {"subquery_id": "q1", "evidence_id": "manual-1", "quote": "有效协议资料"},
            {"subquery_id": "q1", "evidence_id": "manual-1", "quote": "第二条必要条件资料"}]
        coverage = NODE.build_multiquery_evidence(initial, NODE.select_answer_documents(initial))
        self.assertEqual(coverage[1]["coverage"], "missing")
        self.assertEqual(coverage[1]["missing_dependency_quote_count"], 1)

    def test_missing_ids_do_not_collapse_distinct_documents(self):
        first = document("remove-a", ["q1"], text="第一份不同资料")
        second = document("remove-b", ["q2"], text="第二份不同资料")
        del first["evidence_id"], second["evidence_id"]
        docs = NODE.select_answer_documents(state(rows=[first, second]))
        self.assertEqual(len(docs), 2)
        self.assertNotEqual(docs[0]["evidence_id"], docs[1]["evidence_id"])

    def test_invalid_plans_and_associations_are_rejected(self):
        cases = []
        broken = state()
        broken["query_plan"]["subqueries"][1]["id"] = "q1"
        cases.append(broken)
        broken = state()
        broken["reranked_docs"][0]["covered_subquery_ids"] = "q1"
        cases.append(broken)
        broken = state()
        broken["reranked_docs"][0]["subquery_scores"] = "invalid"
        cases.append(broken)
        for initial in cases:
            before = deepcopy(initial)
            with self.assertRaises(ValueError):
                NODE.select_answer_documents(initial)
            self.assertEqual(initial, before)

    def test_single_mode_keeps_existing_source_selection(self):
        initial = state(rows=[document("manual", ["q1"]), document("web", ["q2"], source="web")],
                        original_query="B3-241H 如何安装底座？", rewritten_query="B3-241H 如何安装底座？")
        initial["query_plan"] = {"mode": "single", "subqueries": []}
        docs = NODE.select_answer_documents(initial)
        self.assertEqual([doc["evidence_id"] for doc in docs], ["manual"])
        payload = json.loads(NODE.build_answer_prompt(initial, docs)[1]["content"])
        self.assertNotIn("subquestions", payload)
        self.assertEqual(payload["evidence_policy"]["mode"], "local_first")

    def test_prompt_distinguishes_candidate_presence_from_answerability(self):
        initial = state()
        messages = NODE.build_answer_prompt(initial, NODE.select_answer_documents(initial))
        self.assertIn("并不证明该题的全部条件已被回答", messages[0]["content"])
        self.assertIn("missing、failed或blocked", messages[0]["content"])
        payload = json.loads(messages[1]["content"])
        self.assertEqual(payload["original_query"], initial["original_query"])
        self.assertTrue(all(row["answerability"] == "verify_from_evidence" for row in payload["subquestions"]))


class MultiqueryDelivery(OfflineOnly, unittest.IsolatedAsyncioTestCase):
    async def test_generate_save_and_final_happen_once(self):
        initial = state(rows=[document("q1-only", ["q1"])], is_stream=True)
        before = deepcopy(initial)
        emitted = []

        async def emit(event, data):
            emitted.append((event, deepcopy(data)))

        async def generate(messages, *, is_stream, emit_delta):
            payload = json.loads(messages[1]["content"])
            self.assertEqual(payload["subquestions"][1]["coverage"], "missing")
            await emit_delta("第一部分有依据 [1]。第二部分资料不足。")
            return "第一部分有依据 [1]。第二部分资料不足。"

        runtime = SimpleNamespace(context=SimpleNamespace(emit=emit, history_store=object(),
                                                         defer_answer_persistence=False))
        with patch.object(NODE, "generate_answer", side_effect=generate) as model, \
             patch.object(NODE, "save_chat_message", new_callable=AsyncMock) as save, \
             patch.object(NODE, "refresh_minio_image_urls", side_effect=lambda values: values):
            result = await NODE.node_answer_output(initial, runtime)
        model.assert_awaited_once()
        save.assert_awaited_once()
        self.assertEqual(save.call_args.args[3], initial["rewritten_query"])
        self.assertEqual([event for event, _ in emitted], ["delta", "final"])
        self.assertEqual(result["evidence_coverage"], {"q1": "supported", "q2": "missing"})
        self.assertEqual(initial, before)

    async def test_no_evidence_avoids_model_and_updates_coverage(self):
        initial = state(rows=[])
        initial["subquery_results"]["q2"]["status"] = "blocked"
        with patch.object(NODE, "generate_answer", new_callable=AsyncMock) as model, \
             patch.object(NODE, "save_chat_message", new_callable=AsyncMock) as save, \
             patch.object(NODE, "refresh_minio_image_urls", side_effect=lambda values: values):
            result = await NODE.node_answer_output(initial)
        model.assert_not_awaited()
        save.assert_awaited_once()
        self.assertEqual(result["evidence_coverage"], {"q1": "missing", "q2": "blocked"})
        self.assertEqual(result["answer_status"], "insufficient_evidence")

    async def test_logs_exclude_questions_and_document_contents(self):
        initial = state()
        with self.assertLogs("zhanggui", level="INFO") as captured, \
             patch.object(NODE, "generate_answer", return_value="根据资料回答 [1]。"), \
             patch.object(NODE, "save_chat_message", new_callable=AsyncMock), \
             patch.object(NODE, "refresh_minio_image_urls", side_effect=lambda values: values):
            await NODE.node_answer_output(initial)
        output = "\n".join(captured.output)
        self.assertIn("select_multiquery_documents", output)
        self.assertIn("build_multiquery_evidence", output)
        self.assertIn("耗时=", output)
        self.assertNotIn(PRIVATE, output)
        self.assertNotIn("B3-241H", output)
        self.assertNotIn("https://", output)


if __name__ == "__main__":
    unittest.main(verbosity=2)
