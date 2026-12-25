"""带权 RRF 离线验收：手算分数、Milvus 结果兼容、状态合并与日志脱敏。

不读取 .env，不连接模型、数据库或网络；仅使用人工构造的检索结果。
"""

from copy import deepcopy
from dataclasses import replace
import importlib
from pathlib import Path
import socket
import sys
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

NODE = importlib.import_module("app.query_process.agent.nodes.node_rrf")
LEGACY = importlib.import_module("kb.query_process.node_rrf")
CHECK = TestCase()
PRIVATE = "PRIVATE_RRF_TEST"
QUESTION, HYDE = "question_vector", "hyde_vector"
CONFIG = NODE.RRFConfig()


def chunk(pk, *, collection="check_chunks", **updates):
    row = {
        "pk": pk, "collection_name": collection,
        "evidence_id": f"milvus:{collection}:{pk}", "source_type": "milvus",
        "file_title": PRIVATE + "_文件", "content": PRIVATE + f"_内容{pk}",
        "item_name": PRIVATE + "_商品", "import_version": "version-active",
        "score": float(pk) / 100, "score_type": "weighted_hybrid",
        "metadata": {"nested": {"marker": PRIVATE}},
    }
    row.update(updates)
    return row


def current_state(**updates):
    state = {
        "task_id": "rrf-offline-task", "session_id": "rrf-offline-session",
        "original_question": PRIVATE + "_原问题", "rewritten_query": PRIVATE + "_改写问题",
        "embedding_chunks": [chunk(1), chunk(2), chunk(3)],
        "hyde_embedding_chunks": [chunk(2, score=0.9), chunk(4), chunk(1, score=0.8)],
        "hyde_chunks": [chunk(999)],
        "web_search_docs": [{"title": PRIVATE, "url": "https://example.invalid/", "snippet": PRIVATE}],
        "retrieved_chunks": [chunk(9999)], "rrf_chunks": [chunk(9999)],
        "query_node_trace": [],
    }
    state.update(updates)
    return state


def invoke_unchanged(state, *, config=CONFIG):
    before = deepcopy(state)
    with patch.object(NODE, "load_rrf_config", return_value=config):
        result = NODE.node_rrf(state)
    CHECK.assertEqual(state, before)
    return result


def ids(ranked):
    return [document.get("pk", document.get("chunk_id")) for document, _ in ranked]


class GetOnlyHit:
    """模拟仅通过 .get('entity') 取字段的 Hit。"""

    def __init__(self, entity, identifier, distance):
        self.values = {"entity": entity, "id": identifier, "distance": distance}

    def get(self, name):
        return self.values.get(name)


class AttrHit:
    def __init__(self, entity, identifier, distance):
        self.entity = entity
        self.id = identifier
        self.distance = distance


def check_result_parsing():
    CHECK.assertIs(NODE.node_rrf, LEGACY.node_rrf)
    rows = [
        {"id": 11, "distance": 0.7, "collection_name": "raw", "entity": {"content": PRIVATE}},
        {"chunk_id": "source-12", "content": PRIVATE},
        chunk(13), GetOnlyHit({"content": PRIVATE}, 14, 0.4),
        AttrHit({"content": PRIVATE}, "hit-15", 0.5), 16, "id-17",
    ]
    before = deepcopy(rows[:3])
    parsed = NODE.parse_milvus_results(rows)
    CHECK.assertEqual([row["chunk_id"] for row in parsed], [11, "source-12", 13, 14, "hit-15", 16, "id-17"])
    CHECK.assertEqual(parsed[0]["collection_name"], "raw")
    CHECK.assertEqual(parsed[0]["score"], 0.7)
    CHECK.assertEqual(parsed[3]["score"], 0.4)
    CHECK.assertEqual(parsed[4]["score"], 0.5)
    CHECK.assertEqual(parsed[-2], {"chunk_id": 16})
    CHECK.assertEqual(parsed[-1], {"chunk_id": "id-17"})
    CHECK.assertEqual(rows[:3], before)
    parsed[2]["metadata"]["nested"]["marker"] = "changed"
    CHECK.assertEqual(rows[2]["metadata"]["nested"]["marker"], PRIVATE)
    CHECK.assertEqual(NODE.parse_milvus_results(None), [])
    CHECK.assertEqual(NODE.parse_milvus_results([]), [])
    CHECK.assertEqual(NODE.parse_milvus_results([[{"id": 18, "entity": {}}]]), [{"pk": 18, "chunk_id": 18}])
    # 实际安装的 pymilvus Hit，以及实体源编号相同但数据库主键不同的情况。
    from pymilvus.client.abstract import Hit
    hit = Hit({"custom_pk": 19, "entity": {"content": PRIVATE}}, pk_name="custom_pk")
    CHECK.assertEqual(NODE.parse_milvus_results([hit])[0]["pk"], 19)
    separate = NODE.parse_milvus_results([
        {"id": 20, "entity": {"chunk_id": "source-1"}},
        {"id": 21, "entity": {"chunk_id": "source-1"}},
    ])
    CHECK.assertEqual(len(NODE.weighted_rrf([(separate, 1)])), 2)
    for invalid in ([{"pk": 1, "chunk_id": True}], [{"pk": 1, "chunk_id": []}],
                    [{"id": 2, "entity": {"pk": 1}}]):
        with CHECK.assertRaises(ValueError):
            NODE.parse_milvus_results(invalid)
    for invalid in ([None], [True], [0.5], [" "], [{}], [{"chunk_id": ""}], [{"entity": [1, 2]}]):
        with CHECK.assertRaises(ValueError):
            NODE.parse_milvus_results(invalid)


def check_manual_scores_and_consensus():
    sources = [([{"chunk_id": 1}, {"chunk_id": 2}, {"chunk_id": 3}], 1.0),
               ([{"chunk_id": 2}, {"chunk_id": 4}, {"chunk_id": 1}], 1.0)]
    before = deepcopy(sources)
    ranked = NODE.weighted_rrf(sources)
    CHECK.assertEqual(ids(ranked), [2, 1, 4, 3])
    expected = {1: 1 / 61 + 1 / 63, 2: 1 / 62 + 1 / 61, 3: 1 / 63, 4: 1 / 62}
    for doc, score in ranked:
        CHECK.assertAlmostEqual(score, expected[doc["chunk_id"]], places=14)
    CHECK.assertGreater(ranked[1][1], ranked[2][1])
    CHECK.assertEqual(sources, before)
    CHECK.assertTrue(all(isinstance(pair, tuple) and len(pair) == 2 for pair in ranked))


def check_weights_and_k():
    first = [{"chunk_id": "question"}]
    second = [{"chunk_id": "hyde"}]
    weighted = NODE.weighted_rrf([(first, 0.2), (second, 0.8)])
    CHECK.assertEqual(ids(weighted), ["hyde", "question"])
    CHECK.assertAlmostEqual(weighted[0][1], 0.8 / 61)
    CHECK.assertAlmostEqual(weighted[1][1], 0.2 / 61)
    scaled = NODE.weighted_rrf([(first, 2), (second, 8)])
    for (doc, score), (scaled_doc, scaled_score) in zip(weighted, scaled):
        CHECK.assertEqual(doc, scaled_doc)
        CHECK.assertAlmostEqual(scaled_score, score * 10)
    for k in (0, 1, 60, 1000):
        result = NODE.weighted_rrf([([{"chunk_id": 1}, {"chunk_id": 2}], 3.0)], k=k)
        CHECK.assertAlmostEqual(result[0][1], 3 / (k + 1))
        CHECK.assertAlmostEqual(result[1][1], 3 / (k + 2))
    # k 增大后，头名相对第二名的优势减小。
    CHECK.assertGreater((1 / 1) / (1 / 2), (1 / 61) / (1 / 62))


def check_duplicates_and_position():
    rows = [{"chunk_id": 1}, {"chunk_id": 1}, {"chunk_id": 2}]
    result = NODE.weighted_rrf([(rows, 1.0), ([{"chunk_id": 2}], 1.0)])
    CHECK.assertEqual(ids(result), [2, 1])
    CHECK.assertAlmostEqual(result[0][1], 1 / 63 + 1 / 61)
    CHECK.assertAlmostEqual(result[1][1], 1 / 61)
    state = current_state(embedding_chunks=[chunk(1), chunk(1), chunk(2)],
                          hyde_embedding_chunks=[chunk(2)])
    output = invoke_unchanged(state)["rrf_chunks"]
    by_id = {row["pk"]: row for row in output}
    CHECK.assertEqual(by_id[1]["source_ranks"], {QUESTION: 1})
    CHECK.assertEqual(by_id[2]["source_ranks"], {QUESTION: 3, HYDE: 1})


def check_limits_empty_and_ties():
    docs = [{"chunk_id": number} for number in range(15)]
    CHECK.assertEqual(len(NODE.weighted_rrf([(docs, 1.0)])), 15)
    CHECK.assertEqual(ids(NODE.weighted_rrf([(docs, 1.0)], max_results=10)), list(range(10)))
    CHECK.assertEqual(NODE.weighted_rrf([(docs, 1.0)], max_results=0), [])
    CHECK.assertEqual(NODE.weighted_rrf([]), [])
    CHECK.assertEqual(NODE.weighted_rrf([([], 1.0), ([], 1.0)]), [])
    CHECK.assertEqual(ids(NODE.weighted_rrf([([{"chunk_id": "B"}], 1), ([{"chunk_id": "A"}], 1)])), ["B", "A"])
    CHECK.assertEqual(ids(NODE.weighted_rrf([(docs, 0), ([{"chunk_id": 99}], 1)])), [99])
    output = invoke_unchanged(current_state(embedding_chunks=[chunk(i) for i in range(15)], hyde_embedding_chunks=[]))
    CHECK.assertEqual([row["pk"] for row in output["rrf_chunks"]], list(range(10)))
    output = invoke_unchanged(current_state(embedding_chunks=[], hyde_embedding_chunks=[]))
    CHECK.assertEqual(output["rrf_chunks"], [])
    CHECK.assertEqual(output["retrieved_chunks"], [])


def check_identity_and_conflicts():
    # 两个集合的相同数据库主键不能合并；同一集合的 pk 优先于历史源 chunk_id。
    a = chunk(7, collection="a", chunk_id="source-A")
    b = chunk(7, collection="b", chunk_id="source-A")
    c = chunk(7, collection="a", chunk_id="source-B")
    result = NODE.weighted_rrf([([a], 1), ([b, c], 1)])
    CHECK.assertEqual(len(result), 2)
    CHECK.assertEqual(result[0][0]["collection_name"], "a")
    CHECK.assertAlmostEqual(result[0][1], 1 / 61 + 1 / 62)
    CHECK.assertAlmostEqual(result[1][1], 1 / 61)
    for field in ("content", "file_title", "item_name", "import_version"):
        with CHECK.assertRaises(ValueError):
            NODE.weighted_rrf([([chunk(1)], 1), ([chunk(1, **{field: "conflict"})], 1)])
    # 不同分值是不同检索方向的正常现象，不能被判定为正文冲突。
    result = NODE.weighted_rrf([([chunk(1, score=0.1)], 1), ([chunk(1, score=0.9)], 1)])
    CHECK.assertEqual(len(result), 1)
    CHECK.assertEqual(result[0][0]["score"], 0.1)


def check_branch_authority_and_aliases():
    sources = NODE.extract_rrf_sources(current_state())
    CHECK.assertEqual([row["pk"] for row in sources[QUESTION]], [1, 2, 3])
    CHECK.assertEqual([row["pk"] for row in sources[HYDE]], [2, 4, 1])
    state = current_state()
    state.pop("hyde_embedding_chunks")
    CHECK.assertEqual([row["pk"] for row in NODE.extract_rrf_sources(state)[HYDE]], [999])
    for status in ("complete", "failed", "skipped"):
        state = current_state(retrieval_results={QUESTION: {"status": status, "chunks": []},
                                                HYDE: {"status": status, "chunks": []}})
        CHECK.assertEqual(NODE.extract_rrf_sources(state), {QUESTION: [], HYDE: []})
        CHECK.assertEqual(invoke_unchanged(state)["rrf_chunks"], [])
    branch = {QUESTION: {"status": "complete", "chunks": [chunk(42)]},
              HYDE: {"status": "failed", "chunks": []}}
    CHECK.assertEqual([row["pk"] for row in invoke_unchanged(current_state(retrieval_results=branch))["rrf_chunks"]], [42])
    state = current_state(retrieval_plan={"enabled_directions": [QUESTION]})
    CHECK.assertEqual(NODE.extract_rrf_sources(state)[HYDE], [])
    output = invoke_unchanged(state)["rrf_chunks"]
    CHECK.assertEqual([row["pk"] for row in output], [1, 2, 3])
    CHECK.assertTrue(all(row["retrieval_directions"] == [QUESTION] for row in output))


def check_excludes_other_sources():
    state = current_state(retrieval_results={
        "web_search": {"status": "complete", "chunks": [chunk(101)]},
        "knowledge_graph": {"status": "complete", "chunks": [chunk(102)]},
    })
    output = invoke_unchanged(state)
    CHECK.assertEqual([row["pk"] for row in output["rrf_chunks"]], [2, 1, 4, 3])
    CHECK.assertNotIn("retrieval_results", output)
    CHECK.assertNotIn("web_search_docs", output)
    CHECK.assertEqual(set(NODE.extract_rrf_sources(state)), {QUESTION, HYDE})


def check_node_partial_update_provenance():
    state = current_state()
    # 上游残留的名次必须由本路实际列表位置替换。
    state["embedding_chunks"][0].update(source_ranks={QUESTION: 99, "web_search": 1},
                                         source_scores={QUESTION: -999},
                                         retrieval_directions=["web_search"])
    output = invoke_unchanged(state)
    CHECK.assertEqual(set(output), {"rrf_chunks", "retrieved_chunks", "query_node_trace"})
    CHECK.assertEqual(output["query_node_trace"], ["node_rrf"])
    CHECK.assertEqual(output["rrf_chunks"], output["retrieved_chunks"])
    CHECK.assertEqual([row["pk"] for row in output["rrf_chunks"]], [2, 1, 4, 3])
    by_id = {row["pk"]: row for row in output["rrf_chunks"]}
    CHECK.assertEqual(by_id[1]["source_ranks"], {QUESTION: 1, HYDE: 3})
    CHECK.assertEqual(by_id[2]["source_ranks"], {QUESTION: 2, HYDE: 1})
    CHECK.assertEqual(by_id[1]["source_scores"], {QUESTION: 0.01, HYDE: 0.8})
    CHECK.assertEqual(by_id[2]["source_scores"], {QUESTION: 0.02, HYDE: 0.9})
    CHECK.assertEqual(by_id[1]["retrieval_directions"], [QUESTION, HYDE])
    CHECK.assertAlmostEqual(by_id[2]["rrf_score"], 1 / 62 + 1 / 61)
    CHECK.assertEqual(by_id[2]["score"], 0.02)
    CHECK.assertEqual(by_id[2]["score_type"], "weighted_hybrid")
    output["rrf_chunks"][0]["metadata"]["nested"]["marker"] = "output changed"
    CHECK.assertEqual(output["retrieved_chunks"][0]["metadata"]["nested"]["marker"], PRIVATE)
    CHECK.assertEqual(state["embedding_chunks"][1]["metadata"]["nested"]["marker"], PRIVATE)


def check_disabled_and_stub():
    zero_hyde = replace(CONFIG, hyde_weight=0)
    state = current_state(hyde_embedding_chunks=[None])
    output = invoke_unchanged(state, config=zero_hyde)
    CHECK.assertEqual([row["pk"] for row in output["rrf_chunks"]], [1, 2, 3])
    with patch.object(NODE, "load_rrf_config") as load, patch.object(NODE, "weighted_rrf") as fuse:
        state = current_state(query_execution_mode="stub")
        before = deepcopy(state)
        result = NODE.node_rrf(state)
        CHECK.assertEqual(state, before)
        CHECK.assertEqual(result, {"rrf_chunks": [], "retrieved_chunks": [], "query_node_trace": ["node_rrf"]})
        load.assert_not_called()
        fuse.assert_not_called()


def check_config_priority():
    with patch.object(NODE, "load_dotenv"), patch.dict(NODE.os.environ, {}, clear=True):
        CHECK.assertEqual(NODE.load_rrf_config({}), CONFIG)
    values = {"RRF_K": "30", "RRF_TOP_K": "7", "RRF_QUESTION_WEIGHT": "0.6", "RRF_HYDE_WEIGHT": "0.4"}
    with patch.object(NODE, "load_dotenv"), patch.dict(NODE.os.environ, values, clear=True):
        CHECK.assertEqual(NODE.load_rrf_config({}), NODE.RRFConfig(30, 7, 0.6, 0.4))
        state = {"retrieval_plan": {"rrf_k": 0, "rrf_top_k": 3, "rrf_weights": {QUESTION: 2}}}
        CHECK.assertEqual(NODE.load_rrf_config(state), NODE.RRFConfig(0, 3, 2, 0.4))
        CHECK.assertEqual(NODE.load_rrf_config({"retrieval_plan": {"rrf_weights": {HYDE: 0}}}),
                          NODE.RRFConfig(30, 7, 0.6, 0))


def check_invalid_inputs():
    for args in ({"k": -1}, {"k": True}, {"k": 0.5}, {"k": 1_000_001},
                 {"max_results": -1}, {"max_results": True}, {"max_results": 2.5}, {"max_results": 1001}):
        with CHECK.assertRaises(ValueError):
            NODE.weighted_rrf([], **args)
    for invalid in (None, {}, (), [1], [([],)], [([], 1, 2)], [(None, 1)], [(["id"], 1)], [([{}], 1)]):
        with CHECK.assertRaises(ValueError):
            NODE.weighted_rrf(invalid)
    for weight in (-1, True, "1", None, float("nan"), float("inf"), 1_000_001):
        with CHECK.assertRaises(ValueError):
            NODE.weighted_rrf([([], weight)])
        with CHECK.assertRaises(ValueError):
            NODE.RRFConfig(question_weight=weight)
    for updates in ({"top_k": 0}, {"top_k": True}, {"top_k": 1001}, {"k": -1},
                    {"question_weight": 0, "hyde_weight": 0}):
        with CHECK.assertRaises(ValueError):
            NODE.RRFConfig(**updates)
    for updates in ({"retrieval_results": []}, {"retrieval_plan": []},
                    {"embedding_chunks": "invalid"}, {"hyde_embedding_chunks": None},
                    {"retrieval_results": {QUESTION: {"status": "pending", "chunks": []}}},
                    {"retrieval_results": {QUESTION: {"status": "complete", "chunks": None}}},
                    {"retrieval_plan": {"enabled_directions": "question_vector"}}):
        with CHECK.assertRaises(ValueError):
            NODE.extract_rrf_sources(current_state(**updates))
    for key, value in (("RRF_K", "nan"), ("RRF_TOP_K", "0"), ("RRF_QUESTION_WEIGHT", "nan"),
                       ("RRF_HYDE_WEIGHT", "inf")):
        with patch.object(NODE, "load_dotenv"), patch.dict(NODE.os.environ, {key: value}, clear=True):
            with CHECK.assertRaises(ValueError):
                NODE.load_rrf_config({})
    for plan in ({"rrf_weights": []}, {"rrf_weights": {"web_search": 1}}, {"rrf_k": True},
                 {"rrf_weights": {QUESTION: 0, HYDE: 0}}):
        with patch.object(NODE, "load_dotenv"), patch.dict(NODE.os.environ, {}, clear=True):
            with CHECK.assertRaises(ValueError):
                NODE.load_rrf_config({"retrieval_plan": plan})


def check_graph_merge():
    from langgraph.graph import END, START, StateGraph
    from state import WorkflowState

    def question(_):
        return {"embedding_chunks": [chunk(1), chunk(2)], "query_node_trace": ["question"],
                "retrieval_results": {QUESTION: {"status": "complete", "query": "fixture", "chunks": [chunk(1), chunk(2)]}}}

    def hyde(_):
        rows = [chunk(2), chunk(3)]
        return {"hyde_embedding_chunks": rows, "query_node_trace": ["hyde"],
                "retrieval_results": {HYDE: {"status": "complete", "query": "fixture", "chunks": rows}}}

    graph = StateGraph(WorkflowState)
    graph.add_node("question", question)
    graph.add_node("hyde", hyde)
    graph.add_node("node_rrf", NODE.node_rrf)
    graph.add_edge(START, "question")
    graph.add_edge(START, "hyde")
    graph.add_edge(["question", "hyde"], "node_rrf")
    graph.add_edge("node_rrf", END)
    initial = current_state(retrieval_results={})
    before = deepcopy(initial)
    with patch.object(NODE, "load_rrf_config", return_value=CONFIG):
        output = graph.compile().invoke(initial)
    CHECK.assertEqual(initial, before)
    CHECK.assertEqual(set(output["query_node_trace"]), {"question", "hyde", "node_rrf"})
    CHECK.assertEqual(output["query_node_trace"][-1], "node_rrf")
    CHECK.assertEqual(set(output["retrieval_results"]), {QUESTION, HYDE})
    CHECK.assertEqual([row["pk"] for row in output["rrf_chunks"]], [2, 1, 3])
    CHECK.assertEqual(output["rrf_chunks"], output["retrieved_chunks"])
    CHECK.assertEqual([row["pk"] for row in output["embedding_chunks"]], [1, 2])
    CHECK.assertEqual([row["pk"] for row in output["hyde_embedding_chunks"]], [2, 3])
    CHECK.assertEqual(output["original_question"], initial["original_question"])
    CHECK.assertEqual(output["web_search_docs"], initial["web_search_docs"])


def check_logs_safe():
    with CHECK.assertLogs("zhanggui", level="DEBUG") as logs:
        invoke_unchanged(current_state())
        with patch.object(NODE, "load_rrf_config", side_effect=RuntimeError(PRIVATE + "_secret_response")):
            with CHECK.assertRaises(RuntimeError):
                NODE.node_rrf(current_state())
    messages = "\n".join(logs.output)
    for name in ("node_rrf", "extract_rrf_sources", "parse_milvus_results", "weighted_rrf"):
        CHECK.assertIn(f"[{name}] 开始", messages)
        CHECK.assertIn(f"[{name}] 完成", messages)
    CHECK.assertIn("本地候选数=", messages)
    CHECK.assertIn("耗时=", messages)
    CHECK.assertIn("异常类型=RuntimeError", messages)
    CHECK.assertIn("位置=", messages)
    CHECK.assertNotIn(PRIVATE, messages)
    CHECK.assertNotIn("secret_response", messages)
    CHECK.assertNotIn("https://example.invalid/", messages)


def main():
    groups = (
        ("Milvus 字典/Hit/实体/ID 标准化、无输入修改与非法结果拒绝", check_result_parsing),
        ("k=60 手工分数、多路共同命中提升及元组返回契约", check_manual_scores_and_consensus),
        ("不同来源权重、非归一化权重线性缩放及 k 的排名作用", check_weights_and_k),
        ("同路重复只计首次，保留真实列表位置与首次名次溯源", check_duplicates_and_position),
        ("全量/TopN/默认Top10、零命中、同分稳定次序与零权重", check_limits_empty_and_ties),
        ("跨集合主键隔离、数据库pk优先、正文与版本冲突拒绝", check_identity_and_conflicts),
        ("上游分支状态权威、空结果不复用旧数据、HyDE字段兼容", check_branch_authority_and_aliases),
        ("只融合两路向量，不纳入联网与图谱结果", check_excludes_other_sources),
        ("局部状态更新、独立输出副本、排名分数溯源与原分数保留", check_node_partial_update_provenance),
        ("禁用来源不解析，骨架模式不读配置且清空旧融合结果", check_disabled_and_stub),
        ("配置默认值、环境值与单请求覆盖优先级", check_config_priority),
        ("非法输入、权重、参数与分支配置前置拒绝", check_invalid_inputs),
        ("真实 LangGraph 并行召回汇合及共享状态无损合并", check_graph_merge),
        ("成功失败日志含计数耗时位置且不泄露正文与异常原文", check_logs_safe),
    )
    with patch.object(NODE, "load_dotenv"), \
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
