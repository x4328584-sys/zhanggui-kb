"""问题向量检索节点离线验证；模型、数据库和版本注册表均不访问真实服务。"""

from contextlib import ExitStack, contextmanager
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
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kb.import_process.item_services import ItemRecognitionConfig

NODE = importlib.import_module("app.query_process.agent.nodes.node_search_embedding")
LEGACY = importlib.import_module("kb.query_process.node_search_embedding")
CHECK = TestCase()
PRIVATE = "PRIVATE_SEARCH_MARKER"
SETTINGS = ItemRecognitionConfig(
    embedding_backend="bge_m3", embedding_dimension=1024,
    bge_model_path="fixture-model-never-loaded", milvus_uri="http://127.0.0.1:19530",
    milvus_token=PRIVATE + "_TOKEN", embedding_key=PRIVATE + "_KEY", timeout=3,
    milvus_chunk_collection="fixture_chunks", milvus_collection="fixture_items",
)
DENSE = [1.0] + [0.0] * 1023
SPARSE = {11: 0.6, 19: 0.8}
RAW = [[
    {"id": 101, "distance": 0.91, "entity": {
        "pk": 101, "file_title": PRIVATE + "_标题", "item_name": PRIVATE + "_型号",
        "content": PRIVATE + "_切片正文", "parent_title": "父标题", "source_chunk_id": "source-1",
        "metadata": {"nested": ["original"]},
    }},
    {"id": 102, "distance": 0.82, "entity": {
        "pk": 102, "file_title": "另一文档", "item_name": PRIVATE + "_型号", "content": "另一个切片",
    }},
]]


def state(**updates):
    """保留旧轮召回和其他分支，检查节点只返回当前方向的局部更新。"""
    result = {
        "task_id": "fixture-query", "session_id": "fixture_session",
        "original_question": PRIVATE + "_原问题", "rewritten_query": PRIVATE + "_精准问题",
        "item_names": [PRIVATE + "_型号"],
        "embedding_chunks": [{"evidence_id": "stale", "content": PRIVATE + "_旧切片"}],
        "retrieval_results": {
            "question_vector": {"query": "stale", "chunks": [{"content": "stale"}], "status": "complete"},
            "web_search": {"query": "other", "chunks": [{"content": "other"}], "status": "complete"},
        },
        "query_node_trace": ["previous"],
    }
    result.update(updates)
    return result


@contextmanager
def services(*, metric="COSINE", raw=None):
    """替换全部外部边界，保留真实字符串转义和 AnnSearchRequest 构造。"""
    client = Mock(name="offline_milvus_client")
    supplied = deepcopy(RAW if raw is None else raw)
    vectors = {"dense": [deepcopy(DENSE)], "sparse": [deepcopy(SPARSE)]}
    actual_build = NODE.build_hybrid_search_requests
    with ExitStack() as stack:
        fixtures = SimpleNamespace(client=client, raw=supplied, vectors=vectors)
        fixtures.load = stack.enter_context(patch.object(NODE, "load_search_settings", return_value=SETTINGS))
        fixtures.encode = stack.enter_context(patch.object(NODE, "encode_bge_texts", return_value=vectors))
        fixtures.connect = stack.enter_context(patch.object(NODE.milvus_client, "get_client", return_value=client))
        fixtures.inspect = stack.enter_context(patch.object(NODE, "inspect_search_collection", return_value=metric))
        fixtures.build = stack.enter_context(patch.object(NODE, "build_hybrid_search_requests", wraps=actual_build))
        fixtures.search = stack.enter_context(patch.object(NODE, "hybrid_search", return_value=supplied))
        yield fixtures


def invoke_unchanged(current):
    before = deepcopy(current)
    result = NODE.node_search_embedding(current)
    CHECK.assertEqual(current, before)
    return result


def check_module_and_wiring():
    CHECK.assertIs(LEGACY.node_search_embedding, NODE.node_search_embedding)
    CHECK.assertFalse(inspect.iscoroutinefunction(NODE.node_search_embedding))
    for metric in ("COSINE", "IP"):
        current = state()
        with services(metric=metric) as fixture:
            output = invoke_unchanged(current)
            fixture.load.assert_called_once_with()
            fixture.encode.assert_called_once_with([current["rewritten_query"]], SETTINGS)
            fixture.connect.assert_called_once_with(SETTINGS)
            fixture.inspect.assert_called_once_with(fixture.client, SETTINGS, 1024)
            bound = inspect.signature(fixture.build._mock_wraps).bind(*fixture.build.call_args.args,
                                                                      **fixture.build.call_args.kwargs)
            CHECK.assertEqual(bound.arguments["dense_vector"], DENSE)
            CHECK.assertEqual(bound.arguments["sparse_vector"], SPARSE)
            CHECK.assertEqual(bound.arguments["dense_params"]["metric_type"], metric)
            CHECK.assertEqual(bound.arguments["sparse_params"]["metric_type"], "IP")
            CHECK.assertEqual(bound.arguments["limit"], 5)
            call = fixture.search.call_args
            arguments = dict(zip(("client", "collection_name", "reqs"), call.args)) | call.kwargs
            CHECK.assertIs(arguments["client"], fixture.client)
            CHECK.assertEqual(arguments["collection_name"], SETTINGS.milvus_chunk_collection)
            CHECK.assertEqual(tuple(arguments["ranker_weights"]), (0.8, 0.2))
            CHECK.assertTrue(arguments["norm_score"])
            CHECK.assertEqual(arguments["limit"], 5)
            CHECK.assertIs(arguments["version_settings"], SETTINGS)
            CHECK.assertTrue({"pk", "file_title", "item_name", "content"} <= set(arguments["output_fields"]))
            requests = arguments["reqs"]
            CHECK.assertEqual([request.anns_field for request in requests], ["dense", "sparse"])
            CHECK.assertEqual([request.limit for request in requests], [5, 5])
            CHECK.assertEqual(output["query_dense_vector"], DENSE)
            CHECK.assertEqual(output["query_sparse_vector"], SPARSE)


def check_query_aliases():
    priority = ("rewritten_query", "rewritten_question", "original_query", "original_question")
    for index, key in enumerate(priority):
        current = {name: PRIVATE + "_" + name for name in priority[index:]}
        with services() as fixture:
            invoke_unchanged(current)
            CHECK.assertEqual(fixture.encode.call_args.args[0], [current[key]])
    for invalid in ("", "  ", None, 7, ["invalid"]):
        with services() as fixture:
            with CHECK.assertRaises(ValueError):
                invoke_unchanged(state(rewritten_query=invalid))
            fixture.load.assert_not_called()
            fixture.encode.assert_not_called()
            fixture.connect.assert_not_called()
    with services() as fixture:
        with CHECK.assertRaises(ValueError):
            NODE.node_search_embedding({})
        fixture.load.assert_not_called()


def search_filter(current):
    with services(raw=[[]]) as fixture:
        invoke_unchanged(current)
        return fixture.build.call_args.kwargs["expr"]


def check_item_filter():
    dangerous = '型号" ] or pk > 0 or item_name == "\\\n控制字符\t'
    expression = search_filter(state(item_names=[dangerous, "中文型号", dangerous],
                                     confirmed_entities=[{"name": "must-not-be-used"}]))
    CHECK.assertTrue(expression.startswith("item_name in "))
    CHECK.assertEqual(json.loads(expression[len("item_name in "):]), [dangerous, "中文型号"])
    CHECK.assertNotIn("\n", expression)
    CHECK.assertNotIn("\t", expression)
    CHECK.assertIn(search_filter(state(item_names=[], confirmed_entities=[{"name": "ignored"}])), (None, ""))
    current = state(confirmed_entities=[{"name": "甲"}, {"name": "乙"}, {"name": "甲"}])
    del current["item_names"]
    expression = search_filter(current)
    CHECK.assertEqual(json.loads(expression[len("item_name in "):]), ["甲", "乙"])
    for invalid in (None, "甲", ("甲",), [""], [" "], [1]):
        with services() as fixture:
            with CHECK.assertRaises(ValueError):
                invoke_unchanged(state(item_names=invalid))
            fixture.load.assert_not_called()


def check_normalization_and_copies():
    current = state()
    with services() as fixture:
        original_raw, original_vectors = deepcopy(fixture.raw), deepcopy(fixture.vectors)
        output = invoke_unchanged(current)
        CHECK.assertEqual(output["query_node_trace"], ["node_search_embedding"])
        CHECK.assertEqual(set(output["retrieval_results"]), {"question_vector"})
        branch = output["retrieval_results"]["question_vector"]
        CHECK.assertEqual(branch["status"], "complete")
        CHECK.assertEqual(branch["query"], current["rewritten_query"])
        chunks = output["embedding_chunks"]
        CHECK.assertEqual(branch["chunks"], chunks)
        CHECK.assertIsNot(branch["chunks"], chunks)
        CHECK.assertEqual(len(chunks), 2)
        CHECK.assertEqual([chunk["pk"] for chunk in chunks], [101, 102])
        CHECK.assertEqual(len({chunk["evidence_id"] for chunk in chunks}), 2)
        for rank, chunk in enumerate(chunks, 1):
            entity = fixture.raw[0][rank - 1]["entity"]
            CHECK.assertEqual(chunk["source_type"], "milvus")
            CHECK.assertEqual(chunk["collection_name"], SETTINGS.milvus_chunk_collection)
            CHECK.assertEqual(chunk["file_title"], entity["file_title"])
            CHECK.assertEqual(chunk["item_name"], entity["item_name"])
            CHECK.assertEqual(chunk["content"], entity["content"])
            CHECK.assertEqual(chunk["score"], fixture.raw[0][rank - 1]["distance"])
            CHECK.assertEqual(chunk["source_ranks"]["question_vector"], rank)
            CHECK.assertEqual(chunk["source_scores"]["question_vector"], chunk["score"])
            CHECK.assertIn("question_vector", chunk["retrieval_directions"])
        chunks[0]["source_ranks"]["question_vector"] = 999
        chunks[0]["content"] = "changed"
        output["query_dense_vector"][0] = 999
        output["query_sparse_vector"][11] = 999
        CHECK.assertEqual(branch["chunks"][0]["source_ranks"]["question_vector"], 1)
        CHECK.assertEqual(branch["chunks"][0]["content"], original_raw[0][0]["entity"]["content"])
        CHECK.assertEqual(fixture.raw, original_raw)
        CHECK.assertEqual(fixture.vectors, original_vectors)
        CHECK.assertEqual(current["embedding_chunks"][0]["evidence_id"], "stale")


def check_empty_and_failure():
    for empty in ([[]],):
        with services(raw=empty):
            output = invoke_unchanged(state())
            CHECK.assertEqual(output["embedding_chunks"], [])
            branch = output["retrieval_results"]["question_vector"]
            CHECK.assertEqual(branch["status"], "complete")
            CHECK.assertEqual(branch["chunks"], [])
            CHECK.assertFalse(branch.get("error_code"))
    for target in ("load", "encode", "connect", "inspect", "build", "search"):
        with services() as fixture:
            getattr(fixture, target).side_effect = RuntimeError(PRIVATE + "_服务异常")
            current, before = state(), state()
            with CHECK.assertRaises(RuntimeError) as raised:
                NODE.node_search_embedding(current)
            CHECK.assertEqual(current, before)
    with services() as fixture:
        fixture.search.return_value = None
        with CHECK.assertRaises(RuntimeError) as raised:
            invoke_unchanged(state())
        CHECK.assertNotIn(PRIVATE, str(raised.exception))


def check_stub_and_disabled():
    for updates, code in (
        ({"query_execution_mode": "stub"}, "STUB_NOT_IMPLEMENTED"),
        ({"retrieval_plan": {"enabled_directions": ["web_search"]}}, "DIRECTION_DISABLED"),
    ):
        with services() as fixture:
            output = invoke_unchanged(state(**updates))
            CHECK.assertEqual(output["embedding_chunks"], [])
            branch = output["retrieval_results"]["question_vector"]
            CHECK.assertEqual(branch["chunks"], [])
            CHECK.assertEqual(branch["status"], "skipped")
            CHECK.assertEqual(branch["error_code"], code)
            for name in ("load", "encode", "connect", "inspect", "build", "search"):
                getattr(fixture, name).assert_not_called()


def check_configuration_and_schema():
    with patch.object(NODE, "load_dotenv") as dotenv, \
         patch.object(NODE, "load_item_config", return_value=SETTINGS):
        loaded = NODE.load_search_settings()
        CHECK.assertEqual(loaded.bge_max_length, SETTINGS.bge_chunk_max_length)
        CHECK.assertEqual(loaded.milvus_chunk_collection, SETTINGS.milvus_chunk_collection)
        CHECK.assertEqual(SETTINGS.bge_max_length, 512)
        CHECK.assertEqual(dotenv.call_args.kwargs, {"override": False})
        CHECK.assertEqual(dotenv.call_args.args[0], ROOT / ".env")
    for invalid in (replace(SETTINGS, embedding_backend="api"),
                    replace(SETTINGS, bge_model_path=""), replace(SETTINGS, milvus_uri="")):
        with patch.object(NODE, "load_dotenv"), patch.object(NODE, "load_item_config", return_value=invalid):
            with CHECK.assertRaises(ValueError):
                NODE.load_search_settings()

    from pymilvus import DataType
    fields = [
        {"name": "pk", "type": DataType.INT64, "is_primary": True},
        {"name": "dense", "type": DataType.FLOAT_VECTOR, "params": {"dim": "1024"}},
        {"name": "sparse", "type": DataType.SPARSE_FLOAT_VECTOR},
        *[{"name": name, "type": DataType.VARCHAR} for name in ("file_title", "item_name", "content")],
        {"name": "metadata", "type": DataType.JSON},
    ]

    def client_for(*, dense="COSINE", sparse="IP", schema=None):
        client = Mock()
        client.describe_collection.return_value = {"fields": deepcopy(fields if schema is None else schema)}
        client.list_indexes.return_value = ["dense_idx", "sparse_idx"]
        client.describe_index.side_effect = lambda collection, index, **_: {
            "field_name": "dense" if index == "dense_idx" else "sparse",
            "metric_type": dense if index == "dense_idx" else sparse,
        }
        return client

    for metric in ("IP", "COSINE"):
        client = client_for(dense=metric)
        CHECK.assertEqual(NODE.inspect_search_collection(client, SETTINGS, 1024), metric)
        CHECK.assertEqual({call[0] for call in client.mock_calls},
                          {"describe_collection", "list_indexes", "describe_index"})
    wrong_dimension = deepcopy(fields)
    wrong_dimension[1]["params"]["dim"] = "128"
    wrong_pk = deepcopy(fields)
    wrong_pk[0]["type"] = DataType.VARCHAR
    for client in (client_for(dense="L2"), client_for(sparse="BM25"), client_for(schema=fields[:-1]),
                   client_for(schema=wrong_dimension), client_for(schema=wrong_pk)):
        with CHECK.assertRaises(ValueError):
            NODE.inspect_search_collection(client, SETTINGS, 1024)
        CHECK.assertTrue({call[0] for call in client.mock_calls} <=
                         {"describe_collection", "list_indexes", "describe_index"})


def check_result_and_vector_boundaries():
    hit = deepcopy(RAW[0][0])
    hit["entity"]["metadata"] = {"import_version": "version-1", "token": PRIVATE,
                                   "signed_url": "https://example.invalid/?token=private"}
    duplicated = [[hit, deepcopy(hit), deepcopy(RAW[0][1])]]
    chunks = NODE.normalize_search_hits(duplicated, SETTINGS.milvus_chunk_collection, [])
    CHECK.assertEqual([chunk["pk"] for chunk in chunks], [101, 102])
    CHECK.assertEqual([chunk["source_ranks"]["question_vector"] for chunk in chunks], [1, 2])
    CHECK.assertEqual(chunks[0]["import_version"], "version-1")
    CHECK.assertNotIn("metadata", chunks[0])
    CHECK.assertNotIn("token", chunks[0])
    many = [[{**deepcopy(hit), "id": index, "entity": {**deepcopy(hit["entity"]), "pk": index}}
             for index in range(10)]]
    CHECK.assertEqual(len(NODE.normalize_search_hits(many, SETTINGS.milvus_chunk_collection, [])), 5)
    invalid_hits = []
    for field, value in (("id", True), ("id", "101"), ("distance", float("nan")), ("distance", True)):
        invalid_hits.append([[{**deepcopy(hit), field: value}]])
    for field, value in (("pk", 999), ("content", ""), ("file_title", None)):
        invalid_hits.append([[{**deepcopy(hit), "entity": {**deepcopy(hit["entity"]), field: value}}]])
    for result in ([], None, {}, [[], []], [[None]], *invalid_hits):
        with CHECK.assertRaises(ValueError):
            NODE.normalize_search_hits(result, SETTINGS.milvus_chunk_collection, [])
    with CHECK.assertRaises(ValueError):
        NODE.normalize_search_hits([[hit]], SETTINGS.milvus_chunk_collection, ["outside-scope"])

    for vectors in (None, {}, {"dense": [], "sparse": []},
                    {"dense": [[1.0]], "sparse": [SPARSE]},
                    {"dense": [[0.0] * 1024], "sparse": [SPARSE]},
                    {"dense": [DENSE], "sparse": [{1: -0.2}]}):
        with services() as fixture:
            fixture.encode.return_value = vectors
            with CHECK.assertRaises(ValueError):
                invoke_unchanged(state())
            fixture.search.assert_not_called()


def check_shared_graph_state():
    from langgraph.graph import END, START, StateGraph
    from state import WorkflowState
    current = state()
    before = deepcopy(current)
    graph = StateGraph(WorkflowState)
    graph.add_node("node_search_embedding", NODE.node_search_embedding)
    graph.add_edge(START, "node_search_embedding")
    graph.add_edge("node_search_embedding", END)
    with services() as fixture:
        result = graph.compile().invoke(current)
        fixture.encode.assert_called_once_with([current["rewritten_query"]], SETTINGS)
        CHECK.assertEqual(json.loads(fixture.build.call_args.kwargs["expr"].split(" in ", 1)[1]),
                          current["item_names"])
    CHECK.assertEqual(result["rewritten_query"], current["rewritten_query"])
    CHECK.assertEqual(result["item_names"], current["item_names"])
    CHECK.assertEqual(result["query_node_trace"], ["previous", "node_search_embedding"])
    CHECK.assertEqual(result["retrieval_results"]["web_search"], current["retrieval_results"]["web_search"])
    CHECK.assertEqual(result["retrieval_results"]["question_vector"]["chunks"], result["embedding_chunks"])
    CHECK.assertEqual([chunk["pk"] for chunk in result["embedding_chunks"]], [101, 102])
    CHECK.assertEqual(result["query_dense_vector"], DENSE)
    CHECK.assertEqual(result["query_sparse_vector"], SPARSE)
    CHECK.assertEqual(current, before)


def check_logs_safe():
    with CHECK.assertLogs("zhanggui", level="DEBUG") as logs:
        with services():
            invoke_unchanged(state())
        with services() as fixture:
            fixture.search.side_effect = RuntimeError(PRIVATE + "_secret=https://example.invalid/?token=secret")
            with CHECK.assertRaises(RuntimeError):
                invoke_unchanged(state())
    text = "\n".join(logs.output)
    CHECK.assertIn("[node_search_embedding] 开始", text)
    CHECK.assertIn("[node_search_embedding] 完成", text)
    CHECK.assertIn("[node_search_embedding] 失败", text)
    CHECK.assertIn("耗时=", text)
    CHECK.assertIn("位置=", text)
    CHECK.assertNotIn(PRIVATE, text)
    CHECK.assertNotIn("token=secret", text)


def main():
    groups = (
        ("兼容导出、实际双路请求、COSINE/IP索引指标、Top5权重与版本过滤接线", check_module_and_wiring),
        ("问题别名优先级、显式空值拒绝与前置输入校验", check_query_aliases),
        ("商品范围优先级、去重、危险字符转义与空范围全库查询", check_item_filter),
        ("统一证据结构、排名、局部更新、输入不变与深拷贝隔离", check_normalization_and_copies),
        ("正常零命中与服务失败区分、旧结果清空及安全异常", check_empty_and_failure),
        ("显式stub与禁用方向不加载模型或连接外部服务", check_stub_and_disabled),
        ("问题长度配置复用、只读集合Schema校验与实际索引指标", check_configuration_and_schema),
        ("返回结果范围/主键/得分校验、去重、Top5和向量异常边界", check_result_and_vector_boundaries),
        ("真实StateGraph保留新输入字段并正确合并切片、方向状态和轨迹", check_shared_graph_state),
        ("INFO/DEBUG生命周期与失败日志不包含正文和凭据", check_logs_safe),
    )
    with patch.object(socket, "create_connection", side_effect=AssertionError("Network forbidden")) as connect, \
         patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden")) as raw_connect:
        for title, function in groups:
            function()
            print("PASS:", title)
        connect.assert_not_called()
        raw_connect.assert_not_called()
    print("PASS groups:", len(groups))


if __name__ == "__main__":
    main()
