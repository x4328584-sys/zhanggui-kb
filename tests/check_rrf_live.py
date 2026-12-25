"""真实普通向量 + HyDE 召回的 RRF 验收；只读已有 Milvus，不导入或删除数据。"""

from copy import deepcopy
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langgraph.graph import END, START, StateGraph
from app.query_process.agent.nodes.node_rrf import load_rrf_config, node_rrf
from app.query_process.agent.nodes.node_search_embedding import load_search_settings, node_search_embedding
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from kb.milvus_client import milvus_client
from kb.milvus_versions import VersionRegistry
from state import WorkflowState, merge_retrieval_results
from workflow_logging import configure_logging, logger


def main():
    output = ROOT / "outputs" / "rrf_live"
    log = configure_logging(output)
    settings = load_search_settings()
    client = milvus_client.get_client(settings)
    versions = VersionRegistry(settings)
    versions.bootstrap(client)
    with versions.search_filter() as expr:
        rows = client.query(settings.milvus_chunk_collection, filter=expr, output_fields=["item_name"],
                            limit=1, consistency_level="Strong", timeout=settings.timeout)
    assert rows, "需要已有生效切片才能执行只读验收"
    state = {"rewritten_query": "迅饶网关如何与小米设备通讯，需要哪些配置步骤？",
             "item_names": [rows[0]["item_name"]],
             "retrieval_plan": {"rrf_k": 60, "rrf_top_k": 10,
                                "rrf_weights": {"question_vector": 1.0, "hyde_vector": 1.0}}}
    direct = node_search_embedding(state)
    hyde = node_search_embedding_hyde(state)
    assert direct["retrieval_results"]["question_vector"]["status"] == "complete"
    assert hyde["retrieval_results"]["hyde_vector"]["status"] == "complete"
    assert hyde["hyde_embedding_chunks"] == hyde["hyde_chunks"]
    state.update(direct)
    state.update({key: value for key, value in hyde.items() if key != "retrieval_results"})
    state["retrieval_results"] = merge_retrieval_results(direct["retrieval_results"], hyde["retrieval_results"])
    state["query_node_trace"] = []
    before = deepcopy(state)
    builder = StateGraph(WorkflowState)
    builder.add_node("node_rrf", node_rrf)
    builder.add_edge(START, "node_rrf")
    builder.add_edge("node_rrf", END)
    result = builder.compile().invoke(state)
    assert state == before
    fused = result["rrf_chunks"]
    assert fused == result["retrieved_chunks"]
    assert result["retrieval_results"] == state["retrieval_results"]
    config = load_rrf_config(state)
    expected, raw, overlap = {}, {}, set()
    for direction, weight in (("question_vector", config.question_weight), ("hyde_vector", config.hyde_weight)):
        for pos, chunk in enumerate(state["retrieval_results"][direction]["chunks"], 1):
            identity = (chunk["collection_name"], chunk["pk"])
            if identity in expected:
                overlap.add(identity)
            expected[identity] = expected.get(identity, 0) + weight / (config.k + pos)
            raw.setdefault(identity, chunk)
    expected_order = sorted(expected, key=lambda key: -expected[key])[:config.top_k]
    assert [(chunk["collection_name"], chunk["pk"]) for chunk in fused] == expected_order
    for chunk in fused:
        identity = (chunk["collection_name"], chunk["pk"])
        assert math.isclose(chunk["rrf_score"], expected[identity], rel_tol=0, abs_tol=1e-14)
        assert chunk["content"] == raw[identity]["content"]
        assert chunk["chunk_id"] == chunk["pk"]
        assert chunk["score"] == raw[identity]["score"]
    report = {
        "status": "passed", "direct_count": len(direct["embedding_chunks"]),
        "hyde_count": len(hyde["hyde_embedding_chunks"]), "overlap_count": len(overlap),
        "fused_count": len(fused), "k": config.k, "weights": [config.question_weight, config.hyde_weight],
        "score_formula_verified": True, "input_unchanged": True, "original_content_and_scores_preserved": True,
        "log_file": str(log.relative_to(ROOT)),
        "ranking": [{"evidence_id": chunk["evidence_id"], "rrf_score": chunk["rrf_score"],
                     "source_ranks": chunk["source_ranks"]} for chunk in fused],
    }
    report_path = output / "result.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[rrf_live_check] 验收通过 | 直接召回=%d | HyDE=%d | 重合=%d | 融合=%d | 输出=%s",
                report["direct_count"], report["hyde_count"], len(overlap), len(fused), report_path)
    print(json.dumps({key: value for key, value in report.items() if key != "ranking"}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"FAIL: {type(error).__name__}（详情见安全日志）")
        raise SystemExit(1) from None
    finally:
        milvus_client.close()
