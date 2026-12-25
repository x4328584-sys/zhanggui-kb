"""Rerank 离线验收：异构证据合并、确定性排序、动态 TopK、状态与安全日志。

仅使用构造数据和评分替身；不读取 .env、不连接网络、不初始化真实模型。
"""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import importlib
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NODE = importlib.import_module("app.query_process.agent.nodes.node_rerank")
LEGACY = importlib.import_module("kb.query_process.node_rerank")
RUNTIME = importlib.import_module("app.lm.reranker_utils")
CHECK = TestCase()
PRIVATE = "PRIVATE_RERANK_TEST"
CONFIG = object()


def local(pk=1, **updates):
    row = {
        "pk": pk, "chunk_id": f"source-{pk}", "collection_name": "check_chunks",
        "evidence_id": f"milvus:check_chunks:{pk}", "source_type": "milvus",
        "file_title": PRIVATE + "_手册", "content": PRIVATE + f"_内容{pk}",
        "item_name": PRIVATE + "_商品", "score": 0.35, "rrf_score": 0.032,
        "source_ranks": {"question_vector": 1, "hyde_vector": 2},
        "metadata": {"nested": {"marker": PRIVATE}},
    }
    row.update(updates)
    return row


def web(index=1, **updates):
    row = {
        "title": PRIVATE + "_网页", "url": f"https://example.invalid/{index}",
        "snippet": PRIVATE + f"_摘要{index}", "score": 0.2,
        "metadata": {"nested": {"marker": PRIVATE}},
    }
    row.update(updates)
    return row


def state(**updates):
    result = {
        "session_id": "rerank-offline-session", "task_id": "rerank-offline-task",
        "original_question": PRIVATE + "_原问题", "rewritten_query": PRIVATE + "_改写问题",
        "rrf_chunks": [local(1), local(2)], "web_search_docs": [web(1)],
        "reranked_docs": [{"text": "stale"}], "reranked_chunks": [{"content": "stale"}],
        "query_node_trace": [],
    }
    result.update(updates)
    return result


def invoke_unchanged(initial, scores=(0.91, 0.90, 0.89)):
    before = deepcopy(initial)
    with patch.object(NODE, "load_reranker_config", return_value=CONFIG), \
         patch.object(NODE, "score_pairs", return_value=list(scores)):
        result = NODE.node_rerank(initial)
    CHECK.assertEqual(initial, before)
    return result


def ranked(*scores):
    return [{"doc": {"text": f"document-{index}", "doc_id": index,
                     "metadata": {"marker": PRIVATE}}, "score": score}
            for index, score in enumerate(scores)]


class GetOnlyHit:
    def __init__(self, entity, identifier, distance):
        self.values = {"entity": entity, "id": identifier, "distance": distance}

    def get(self, name):
        return self.values.get(name)


class AttrHit:
    def __init__(self, entity, identifier, distance):
        self.entity, self.id, self.distance = entity, identifier, distance


def check_local_formats():
    CHECK.assertIs(NODE.node_rerank, LEGACY.node_rerank)
    from pymilvus.client.abstract import Hit
    initial = state(rrf_chunks=[
        local(1),
        {"id": 2, "distance": 0.7, "entity": {"content": "second", "title": "Fallback title"}},
        GetOnlyHit({"content": "third", "item_name": "Fallback item"}, 3, 0.6),
        AttrHit({"content": "fourth"}, "pk-four", 0.5),
        Hit({"custom_pk": 5, "entity": {"content": "fifth"}}, pk_name="custom_pk"),
        {"chunk_id": "id-six", "content": " sixth "},
    ], web_search_docs=[])
    before = deepcopy(initial["rrf_chunks"][0])
    docs = NODE.merge_documents(initial)
    CHECK.assertEqual([doc["doc_id"] for doc in docs], [1, 2, 3, "pk-four", 5, "id-six"])
    CHECK.assertEqual([doc["chunk_id"] for doc in docs], [1, 2, 3, "pk-four", 5, "id-six"])
    CHECK.assertEqual(docs[0]["source_chunk_id"], "source-1")
    CHECK.assertEqual(docs[0]["rrf_score"], 0.032)
    CHECK.assertEqual(docs[0]["source_ranks"], {"question_vector": 1, "hyde_vector": 2})
    CHECK.assertEqual([doc["title"] for doc in docs[:4]],
                      [PRIVATE + "_手册", "Fallback title", "Fallback item", ""])
    CHECK.assertEqual(docs[1]["score"], 0.7)
    CHECK.assertEqual(docs[-1]["text"], "sixth")
    CHECK.assertEqual(docs[-1]["content"], " sixth ")
    CHECK.assertTrue(all(doc["source"] == "local" and doc["url"] == "" for doc in docs))
    docs[0]["metadata"]["nested"]["marker"] = "changed"
    CHECK.assertEqual(initial["rrf_chunks"][0], before)
    CHECK.assertEqual(len(NODE.merge_documents(state(rrf_chunks=[[local(8)]], web_search_docs=[]))), 1)


def check_web_formats_and_cleaning():
    initial = state(rrf_chunks=[], web_search_docs=[
        web(1, url=" https://example.invalid/1 ", snippet=" first ", title=" Title "),
        {"source_url": "http://example.invalid/2", "content": "second", "file_title": "file",
         "evidence_id": "web:existing", "pk": 123, "chunk_id": "old"},
        web(3, title="", item_name="fallback"),
        web(4, url="javascript:alert(1)"), web(5, url="file:///private"),
        web(6, url="https:///no-host"), web(7, url="https://example.invalid/bad path"),
        web(8, url="https://[broken"), web(9, snippet=" "), web(10, snippet=None), None,
    ])
    before = deepcopy(initial)
    with CHECK.assertLogs("zhanggui", level="WARNING") as logs:
        docs = NODE.merge_documents(initial)
    CHECK.assertEqual(len(docs), 3)
    CHECK.assertEqual(initial, before)
    CHECK.assertEqual(docs[0]["text"], "first")
    CHECK.assertEqual(docs[0]["title"], "Title")
    CHECK.assertEqual(docs[0]["url"], "https://example.invalid/1")
    CHECK.assertTrue(docs[0]["evidence_id"].startswith("web:"))
    CHECK.assertEqual(docs[1]["evidence_id"], "web:existing")
    CHECK.assertNotIn("pk", docs[1])
    CHECK.assertEqual(docs[2]["title"], "fallback")
    CHECK.assertTrue(all(doc["source"] == "web" and doc["doc_id"] is None
                         and doc["chunk_id"] is None for doc in docs))
    CHECK.assertIn("数量=8", "\n".join(logs.output))
    docs[0]["metadata"]["nested"]["marker"] = "changed"
    CHECK.assertEqual(initial, before)


def check_source_authority():
    initial = state(rrf_chunks=[], retrieved_chunks=[local(999)], web_search_docs=[], web_chunks=[web(999)])
    CHECK.assertEqual(NODE.merge_documents(initial), [])
    initial.pop("rrf_chunks")
    initial.pop("web_search_docs")
    CHECK.assertEqual([doc["source"] for doc in NODE.merge_documents(initial)], ["local", "web"])
    for status in ("failed", "skipped"):
        CHECK.assertEqual(NODE.merge_documents(state(rrf_chunks=[], retrieval_results={
            "web_search": {"status": status, "chunks": [web(2)]}})), [])
    CHECK.assertEqual(NODE.merge_documents(state(rrf_chunks=[], retrieval_results={
        "web_search": {"status": "complete", "chunks": []}})), [])
    docs = NODE.merge_documents(state(rrf_chunks=[], retrieval_results={
        "web_search": {"status": "complete", "chunks": [web(2)]}}))
    CHECK.assertEqual([doc["url"] for doc in docs], ["https://example.invalid/2"])
    CHECK.assertEqual(NODE.merge_documents(state(rrf_chunks=[], retrieval_plan={
        "enabled_directions": ["question_vector"]})), [])
    # 无 Web 分支时不受其他检索方向的分支记录影响。
    CHECK.assertEqual(len(NODE.merge_documents(state(rrf_chunks=[], retrieval_results={
        "question_vector": {"status": "complete", "chunks": []}}))), 1)


def check_identity_and_duplicates():
    shared = "Same evidence body"
    initial = state(rrf_chunks=[local(1, content=shared), local(1, content=shared),
                               local(1, content=shared, collection_name="other"),
                               local(2, content=shared)],
                    web_search_docs=[web(1, snippet=shared), web(1, snippet=shared),
                                     web(2, snippet=shared), web(1, snippet="different")])
    docs = NODE.merge_documents(initial)
    CHECK.assertEqual([doc["source"] for doc in docs], ["local"] * 3 + ["web"] * 3)
    CHECK.assertEqual(sum(doc["text"] == shared for doc in docs), 5)
    CHECK.assertEqual(len({doc["evidence_id"] for doc in docs[3:]}), 3)
    for updates in ({"content": "conflict"}, {"item_name": "conflict"},
                    {"file_title": "conflict"}, {"import_version": "different"}):
        first = local(1, import_version="active")
        with CHECK.assertRaises(ValueError):
            NODE.merge_documents(state(rrf_chunks=[first, {**first, **updates}], web_search_docs=[]))


def check_merge_invalid_and_empty():
    CHECK.assertEqual(NODE.merge_documents({}), [])
    CHECK.assertEqual(NODE.merge_documents(state(rrf_chunks=[local(1, content=" "), local(2, content=None)],
                                               web_search_docs=[])), [])
    for invalid in ({"rrf_chunks": None}, {"rrf_chunks": "bad"}, {"web_search_docs": None},
                    {"retrieval_results": []}, {"retrieval_plan": []},
                    {"retrieval_plan": {"enabled_directions": "web_search"}},
                    {"retrieval_results": {"web_search": {"status": "pending", "chunks": []}}},
                    {"retrieval_results": {"web_search": {"status": "complete", "chunks": None}}},
                    {"rrf_chunks": [{"content": "ID missing"}]},
                    {"rrf_chunks": [local(True)]}):
        with CHECK.assertRaises(ValueError):
            NODE.merge_documents(state(**invalid))


def check_query_selection():
    CHECK.assertEqual(NODE.extract_rerank_query(state(rewritten_query=" precise ")), "precise")
    for key in ("rewritten_question", "original_query", "original_question"):
        CHECK.assertEqual(NODE.extract_rerank_query({key: " fallback "}), "fallback")
    CHECK.assertEqual(NODE.extract_rerank_query({"original_query": "first", "original_question": "second"}), "first")
    for value in ("", "  ", None, 123, "x" * 16001):
        with CHECK.assertRaises(ValueError):
            NODE.extract_rerank_query({"rewritten_query": value, "original_query": "must not use"})
    with CHECK.assertRaises(ValueError):
        NODE.extract_rerank_query({})


def check_scoring_order_and_isolation():
    docs = NODE.merge_documents(state())
    before = deepcopy(docs)
    with patch.object(NODE, "score_pairs", return_value=[0.7, 0.9, 0.9]) as model:
        result = NODE.score_documents(" query ", docs, CONFIG)
    CHECK.assertEqual([entry["doc"]["source"] for entry in result], ["local", "web", "local"])
    CHECK.assertEqual([entry["doc"]["doc_id"] for entry in result], [2, None, 1])
    CHECK.assertEqual([entry["score"] for entry in result], [0.9, 0.9, 0.7])
    args = model.call_args.args
    CHECK.assertEqual(args[0], "query")
    CHECK.assertIs(args[2], CONFIG)
    CHECK.assertEqual(args[1], [doc["title"] + "\n" + doc["text"] for doc in docs])
    CHECK.assertEqual(docs, before)
    result[0]["doc"]["metadata"]["nested"]["marker"] = "changed"
    CHECK.assertEqual(docs, before)
    with patch.object(NODE, "load_reranker_config", side_effect=AssertionError("Config forbidden")), \
         patch.object(NODE, "score_pairs", side_effect=AssertionError("Model forbidden")):
        CHECK.assertEqual(NODE.score_documents("query", []), [])


def check_scoring_validation():
    docs = [{"text": "first"}, {"text": "second", "title": ""}]
    for scores in ([0.5], [0.5, 0.6, 0.7], [0.5, float("nan")], [float("inf"), 0.5],
                   [-0.1, 0.5], [0.5, 1.01], [True, 0.5], ["0.5", 0.5], (0.5, 0.5), None):
        with patch.object(NODE, "score_pairs", return_value=scores), CHECK.assertRaises(ValueError):
            NODE.score_documents("query", docs, CONFIG)
    for query, items in (("", docs), (None, docs), ("query", None), ("query", [{}]),
                         ("query", [{"text": " "}]), ("query", [{"text": "ok", "title": 123}])):
        with CHECK.assertRaises(ValueError):
            NODE.score_documents(query, items, CONFIG)
    with patch.object(NODE, "score_pairs", return_value=[0, 1]):
        CHECK.assertEqual([row["score"] for row in NODE.score_documents("query", docs, CONFIG)], [1.0, 0.0])


def check_dynamic_cliffs_and_thresholds():
    example = ranked(0.95, 0.93, 0.89, 0.77, 0.71)
    before = deepcopy(example)
    CHECK.assertEqual([row["score"] for row in NODE.dynamic_top_k(example)], [0.95, 0.93, 0.89])
    CHECK.assertEqual(example, before)
    CHECK.assertEqual(len(NODE.dynamic_top_k(ranked(0.8, 0.7, 0.69))), 1)
    CHECK.assertEqual(len(NODE.dynamic_top_k(ranked(0.8, 0.71, 0.70))), 3)
    CHECK.assertEqual(len(NODE.dynamic_top_k(ranked(0.9, 0.79, 0.60))), 1)
    CHECK.assertEqual([row["score"] for row in NODE.dynamic_top_k(ranked(0.11, 0.1, 0.099))], [0.11, 0.1])
    CHECK.assertEqual(NODE.dynamic_top_k(ranked(0.09, 0.01, 0)), [])
    result = NODE.dynamic_top_k(example)
    result[0]["doc"]["metadata"]["marker"] = "changed"
    CHECK.assertEqual(example, before)


def check_dynamic_limits_and_validation():
    CHECK.assertEqual(NODE.dynamic_top_k([]), [])
    CHECK.assertEqual(len(NODE.dynamic_top_k(ranked(0.5))), 1)
    CHECK.assertEqual(len(NODE.dynamic_top_k(ranked(*([0.5] * 15)))), 10)
    with patch.object(NODE, "MIN_TOPK", 3):
        CHECK.assertEqual(len(NODE.dynamic_top_k(ranked(0.9, 0.7, 0.5, 0.3))), 3)
        CHECK.assertEqual(len(NODE.dynamic_top_k(ranked(0.11, 0.09))), 1)
    for value in (None, [{"score": 0.5}], [{"doc": {}, "score": True}], ranked(0.4, 0.5), ranked(1.01)):
        with CHECK.assertRaises(ValueError):
            NODE.dynamic_top_k(value)
    for name, value in (("MAX_TOPK", 11), ("MAX_TOPK", True), ("MIN_TOPK", 0),
                        ("MIN_TOPK", 11), ("SCORE_DROP_THRESHOLD", 0),
                        ("SCORE_DROP_THRESHOLD", float("nan")), ("MIN_RELEVANCE_SCORE", -1)):
        with patch.object(NODE, name, value), CHECK.assertRaises(ValueError):
            NODE.dynamic_top_k(ranked(0.5))


def check_node_state_and_scores():
    initial = state(rerank_max_top_k=1)
    before = deepcopy(initial)
    result = invoke_unchanged(initial, (0.91, 0.90, 0.89))
    CHECK.assertEqual(set(result), {"reranked_docs", "reranked_chunks", "query_node_trace"})
    CHECK.assertEqual(result["query_node_trace"], ["node_rerank"])
    CHECK.assertEqual(len(result["reranked_docs"]), 3)  # 上限不接受请求状态覆盖。
    CHECK.assertEqual([doc["score"] for doc in result["reranked_docs"]], [0.91, 0.90, 0.89])
    CHECK.assertEqual([doc["retrieval_score"] for doc in result["reranked_docs"]], [0.35, 0.35, 0.2])
    CHECK.assertEqual([doc["score"] for doc in result["reranked_chunks"]], [0.35, 0.35, 0.2])
    CHECK.assertEqual([doc["rerank_score"] for doc in result["reranked_chunks"]], [0.91, 0.90, 0.89])
    CHECK.assertEqual(result["reranked_docs"][0]["rrf_score"], 0.032)
    CHECK.assertIsNone(result["reranked_docs"][-1]["chunk_id"])
    CHECK.assertNotIn("chunk_id", result["reranked_chunks"][-1])
    CHECK.assertEqual(result["reranked_chunks"][0]["source_chunk_id"], "source-1")
    result["reranked_docs"][0]["metadata"]["nested"]["marker"] = "changed"
    CHECK.assertEqual(result["reranked_chunks"][0]["metadata"]["nested"]["marker"], PRIVATE)
    CHECK.assertEqual(initial, before)


def check_node_empty_stub_and_failures():
    with patch.object(NODE, "load_reranker_config", side_effect=AssertionError("Config forbidden")), \
         patch.object(NODE, "score_pairs", side_effect=AssertionError("Model forbidden")):
        for initial in (state(query_execution_mode="stub", rrf_chunks=None),
                        state(rrf_chunks=[], web_search_docs=[], rewritten_query="")):
            before = deepcopy(initial)
            result = NODE.node_rerank(initial)
            CHECK.assertEqual(result, {"reranked_docs": [], "reranked_chunks": [], "query_node_trace": ["node_rerank"]})
            CHECK.assertEqual(initial, before)
    CHECK.assertEqual(invoke_unchanged(state(), (0.09, 0.02, 0.0))["reranked_docs"], [])
    with patch.object(NODE, "score_pairs", side_effect=AssertionError("Model must not run")) as model:
        with CHECK.assertRaises(ValueError):
            NODE.node_rerank(state(rewritten_query=""))
        model.assert_not_called()
    before = state()
    with patch.object(NODE, "load_reranker_config", return_value=CONFIG), \
         patch.object(NODE, "score_pairs", side_effect=RuntimeError(PRIVATE)):
        with CHECK.assertRaises(RuntimeError):
            NODE.node_rerank(before)
    CHECK.assertEqual(before, state())


def check_real_graph_merge():
    from langgraph.graph import END, START, StateGraph
    from state import WorkflowState

    def rrf(_):
        return {"rrf_chunks": [local(1), local(2)], "query_node_trace": ["rrf_fixture"]}

    def search(_):
        return {"web_search_docs": [web(1)], "retrieval_results": {"web_search": {
            "status": "complete", "query": "fixture", "chunks": [web(1)]}},
            "query_node_trace": ["web_fixture"]}

    graph = StateGraph(WorkflowState)
    graph.add_node("rrf_fixture", rrf)
    graph.add_node("web_fixture", search)
    graph.add_node("node_rerank", NODE.node_rerank)
    graph.add_edge(START, "rrf_fixture")
    graph.add_edge(START, "web_fixture")
    graph.add_edge(["rrf_fixture", "web_fixture"], "node_rerank")
    graph.add_edge("node_rerank", END)
    initial = state(rrf_chunks=[], web_search_docs=[], retrieval_results={})
    before = deepcopy(initial)
    with patch.object(NODE, "load_reranker_config", return_value=CONFIG), \
         patch.object(NODE, "score_pairs", return_value=[0.88, 0.85, 0.87]) as model:
        output = graph.compile().invoke(initial)
    model.assert_called_once()
    CHECK.assertEqual(initial, before)
    CHECK.assertEqual([doc["source"] for doc in output["reranked_docs"]], ["local", "web", "local"])
    CHECK.assertEqual(output["original_question"], initial["original_question"])
    CHECK.assertEqual(output["query_node_trace"][-1], "node_rerank")
    CHECK.assertEqual(set(output["query_node_trace"]), {"rrf_fixture", "web_fixture", "node_rerank"})
    CHECK.assertEqual(len(output["rrf_chunks"]), 2)
    CHECK.assertEqual(len(output["web_search_docs"]), 1)


def check_source_cliff_regression():
    # 两条网页靠前，随后出现跨来源断崖：旧策略全部删除知识库证据。
    output = invoke_unchanged(state(web_search_docs=[web(1), web(2)]), (0.65, 0.63, 0.94, 0.92))
    docs = output["reranked_docs"]
    CHECK.assertEqual([doc["score"] for doc in docs], [0.94, 0.92, 0.65, 0.63])
    CHECK.assertEqual([doc["source"] for doc in docs], ["web", "web", "local", "local"])
    # 不以保留来源为由引入低分或来源内断崖以下的资料。
    output = invoke_unchanged(state(), (0.65, 0.2, 0.94))
    CHECK.assertEqual([doc["doc_id"] for doc in output["reranked_docs"]], [None, 1])
    output = invoke_unchanged(state(), (0.09, 0.02, 0.8))
    CHECK.assertEqual([doc["source"] for doc in output["reranked_docs"]], ["web"])
    CHECK.assertEqual(invoke_unchanged(state(), (0.09, 0.02, 0.08))["reranked_docs"], [])


def check_source_budgets():
    rows = [{"doc": {"source": source, "doc_id": f"{source}-{i}"}, "score": score}
            for source, score, count in (("web", 0.9, 12), ("local", 0.6, 8)) for i in range(count)]
    before = deepcopy(rows)
    result = NODE.select_evidence(rows)
    CHECK.assertEqual(rows, before)
    CHECK.assertEqual(len(result), 10)
    CHECK.assertEqual(sum(row["doc"]["source"] == "local" for row in result), 8)
    CHECK.assertEqual(sum(row["doc"]["source"] == "web" for row in result), 2)
    CHECK.assertEqual(len(NODE.select_evidence(rows[:12])), 10)  # 无本地可独立使用网页。
    CHECK.assertEqual(NODE.select_evidence([]), [])
    for invalid in (None, [{}], [{"doc": {}, "score": 0.5}], list(reversed(rows)),
                    [{"doc": {"source": "local"}, "score": float("nan")} ]):
        with CHECK.assertRaises(ValueError):
            NODE.select_evidence(invalid)


def check_safe_lifecycle_logs():
    with CHECK.assertLogs("zhanggui", level="DEBUG") as captured:
        invoke_unchanged(state())
        NODE.merge_documents(state(rrf_chunks=[], web_search_docs=[web(1, url="bad-url")]))
        with patch.object(NODE, "load_reranker_config", return_value=CONFIG), \
             patch.object(NODE, "score_pairs", side_effect=RuntimeError(PRIVATE + "_secret_response")), \
             CHECK.assertRaises(RuntimeError):
            NODE.node_rerank(state())
    messages = "\n".join(captured.output)
    for name in ("node_rerank", "merge_documents", "extract_rerank_query", "score_documents", "dynamic_top_k"):
        CHECK.assertIn(f"[{name}] 开始", messages)
        CHECK.assertIn(f"[{name}] 完成", messages)
    for marker in ("输入=", "输出=", "耗时=", "异常类型=RuntimeError", "位置=", "WARNING"):
        CHECK.assertIn(marker, messages)
    for secret in (PRIVATE, "secret_response", "https://example.invalid", "bad-url"):
        CHECK.assertNotIn(secret, messages)


class EncodedBatch(dict):
    """仅供 CPU 数值检查使用，不含真实 tokenizer 或模型。"""

    def to(self, device):
        CHECK.assertEqual(device, "cpu")
        return self


class FakeTokenizer:
    def __init__(self):
        self.batches = []

    def __call__(self, pairs, **kwargs):
        if kwargs.get("return_length"):
            return {"length": [40 if text.endswith("long") else 10 for _, text in pairs]}
        CHECK.assertTrue(kwargs["truncation"])
        CHECK.assertEqual(kwargs["max_length"], 32)
        self.batches.append(deepcopy(pairs))
        return EncodedBatch(pairs=deepcopy(pairs))


def check_runtime_batches_and_shape():
    import torch

    config = RUNTIME.RerankerConfig("unused", device="cpu", batch_size=2, max_length=32)
    tokenizer = FakeTokenizer()
    model = MagicMock(side_effect=lambda pairs: SimpleNamespace(logits=torch.zeros((len(pairs), 1))))
    inputs = ["first", "second-long", "third", "fourth", "fifth-long"]
    with patch.object(RUNTIME, "load_reranker_model", return_value=(tokenizer, model, "cpu")) as load:
        scores = RUNTIME.score_pairs("fixture query", inputs, config)
    CHECK.assertEqual(scores, [0.5] * 5)
    CHECK.assertEqual([len(batch) for batch in tokenizer.batches], [2, 2, 1])
    CHECK.assertEqual([pair[1] for batch in tokenizer.batches for pair in batch], inputs)
    CHECK.assertEqual(model.call_count, 3)
    load.assert_called_once_with(config)
    for logits in (torch.zeros((2, 2)), torch.zeros((1, 1)), torch.tensor([[0.0], [float("nan")]])):
        with patch.object(RUNTIME, "load_reranker_model", return_value=(FakeTokenizer(),
                MagicMock(return_value=SimpleNamespace(logits=logits)), "cpu")), CHECK.assertRaises(ValueError):
            RUNTIME.score_pairs("fixture", ["first", "second"], config)
    # 第二批失败必须抛出，不返回已完成第一批的部分结果，且最终释放推理锁。
    failing = MagicMock(side_effect=[SimpleNamespace(logits=torch.zeros((2, 1))), RuntimeError("fixture")])
    with patch.object(RUNTIME, "load_reranker_model", return_value=(FakeTokenizer(), failing, "cpu")):
        with CHECK.assertRaises(RuntimeError):
            RUNTIME.score_pairs("fixture", inputs, config)
    with ThreadPoolExecutor(max_workers=1) as pool:
        acquired = pool.submit(lambda: RUNTIME._inference_lock.acquire(timeout=1)).result(timeout=3)
        CHECK.assertTrue(acquired)
        pool.submit(RUNTIME._inference_lock.release).result(timeout=3)


def check_runtime_config_and_empty():
    config = RUNTIME.RerankerConfig("unused", device="cpu")
    with patch.object(RUNTIME, "load_reranker_model", side_effect=AssertionError("Model forbidden")) as load:
        CHECK.assertEqual(RUNTIME.score_pairs("fixture", [], config), [])
        for query, texts, cfg in (("", ["text"], config), ("query", None, config),
                                  ("query", [" "], config), ("query", ["text"], None)):
            with CHECK.assertRaises(ValueError):
                RUNTIME.score_pairs(query, texts, cfg)
        load.assert_not_called()
    for updates in ({"model_path": ""}, {"device": "mps"}, {"batch_size": True},
                    {"batch_size": 0}, {"max_length": 31}, {"use_fp16": "true"}):
        with CHECK.assertRaises(ValueError):
            RUNTIME.RerankerConfig(**{"model_path": "unused", **updates})
    with patch.object(RUNTIME, "load_dotenv"), patch.dict(RUNTIME.os.environ, {}, clear=True):
        default = RUNTIME.load_reranker_config()
        CHECK.assertEqual((default.batch_size, default.max_length, default.device), (4, 1024, "auto"))
    with patch.object(RUNTIME, "load_dotenv"), patch.dict(RUNTIME.os.environ, {
            "RERANKER_MODEL_PATH": "fixture-path", "RERANKER_DEVICE": "cpu",
            "RERANKER_USE_FP16": "false", "RERANKER_BATCH_SIZE": "2", "RERANKER_MAX_LENGTH": "128"}, clear=True):
        loaded = RUNTIME.load_reranker_config()
        CHECK.assertEqual((loaded.batch_size, loaded.max_length, loaded.use_fp16), (2, 128, False))
    with patch.object(RUNTIME, "load_dotenv"), patch.dict(RUNTIME.os.environ, {"RERANKER_USE_FP16": "invalid"}, clear=True):
        with CHECK.assertRaises(ValueError):
            RUNTIME.load_reranker_config()


def check_runtime_singleton_concurrent():
    tokenizer, model = object(), MagicMock()
    model.to.return_value = model
    model.eval.return_value = model
    token_factory = MagicMock(return_value=tokenizer)
    model_factory = MagicMock(return_value=model)
    fake_transformers = SimpleNamespace(
        AutoTokenizer=SimpleNamespace(from_pretrained=token_factory),
        AutoModelForSequenceClassification=SimpleNamespace(from_pretrained=model_factory),
    )
    with TemporaryDirectory(prefix="rerank-offline-") as directory:
        for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors"):
            (Path(directory) / name).write_bytes(b"x")
        config = RUNTIME.RerankerConfig(directory, device="cpu")
        with patch.dict(sys.modules, {"transformers": fake_transformers}), \
             patch.object(RUNTIME, "resolve_reranker_device", return_value=("cpu", False)), \
             patch.object(RUNTIME, "_cached_model", None):
            with ThreadPoolExecutor(max_workers=4) as pool:
                outputs = list(pool.map(RUNTIME.load_reranker_model, [config] * 8))
            CHECK.assertTrue(all(output is outputs[0] for output in outputs))
            CHECK.assertIs(outputs[0][0], tokenizer)
            CHECK.assertIs(outputs[0][1], model)
            token_factory.assert_called_once()
            model_factory.assert_called_once()
            CHECK.assertTrue(token_factory.call_args.kwargs["local_files_only"])
            CHECK.assertFalse(model_factory.call_args.kwargs["trust_remote_code"])


def main():
    groups = (
        ("本地 dict/Hit/实体标准化、主键优先与元数据保留", check_local_formats),
        ("联网摘要清洗、HTTP来源验证、非法项跳过及证据ID", check_web_formats_and_cleaning),
        ("权威分支状态、禁用来源、空结果及旧字段兼容", check_source_authority),
        ("来源与集合隔离、重复去除、同ID冲突拒绝", check_identity_and_duplicates),
        ("合并空输入及非法结构验证", check_merge_invalid_and_empty),
        ("查询字段优先级、显式空值拒绝及长度校验", check_query_selection),
        ("标题增强、稳定排序、模型调用契约及深复制", check_scoring_order_and_isolation),
        ("模型分数数量、有限性、范围和输入校验", check_scoring_validation),
        ("95/93/89/77/71示例、首个断崖及最低相关性边界", check_dynamic_cliffs_and_thresholds),
        ("全局Top10硬上限、下限不补低分及非法参数", check_dynamic_limits_and_validation),
        ("局部状态更新、两套输出隔离与原检索分数保留", check_node_state_and_scores),
        ("骨架及空输入不加载模型、无合格结果清空与失败不改状态", check_node_empty_stub_and_failures),
        ("真实LangGraph并行本地与Web来源汇合、状态无损流转", check_real_graph_merge),
        ("跨来源断崖不丢本地依据、来源内低分仍排除", check_source_cliff_regression),
        ("知识库名额优先、网页补充上限与无本地回退", check_source_budgets),
        ("成功失败日志覆盖耗时计数且不泄露问题正文URL", check_safe_lifecycle_logs),
        ("运行工具CPU替身分批、形状验证、失败中止及锁释放", check_runtime_batches_and_shape),
        ("运行工具参数边界、环境读取与空输入不加载模型", check_runtime_config_and_empty),
        ("并发模型初始化复用单例、强制本地文件且不执行远程代码", check_runtime_singleton_concurrent),
    )
    with patch.object(NODE, "load_reranker_config", side_effect=AssertionError("Unexpected config load")), \
         patch.object(NODE, "score_pairs", side_effect=AssertionError("Unexpected real model call")), \
         patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")) as net, \
         patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")) as raw:
        for title, function in groups:
            function()
            print("PASS:", title)
        net.assert_not_called()
        raw.assert_not_called()
    print("PASS groups:", len(groups))


if __name__ == "__main__":
    main()
