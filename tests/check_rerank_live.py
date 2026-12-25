"""只读真实验收：普通/HyDE/Web并行召回→RRF→本地Rerank；不调用答案节点。"""

import asyncio
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langgraph.graph import END, START, StateGraph
from app.lm import reranker_utils
from app.query_process.agent.nodes.node_rrf import node_rrf
from app.query_process.agent.nodes.node_search_embedding import load_search_settings, node_search_embedding
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from app.query_process.agent.nodes.node_web_search_mcp import node_web_search_mcp
from kb.milvus_client import milvus_client
from kb.milvus_versions import VersionRegistry
from state import WorkflowState
from workflow_logging import configure_logging, logger, log_async_step

NODE = importlib.import_module("app.query_process.agent.nodes.node_rerank")


@log_async_step
async def main(log_file: Path):
    settings = load_search_settings()
    client = milvus_client.get_client(settings)
    versions = VersionRegistry(settings)
    versions.bootstrap(client)
    with versions.search_filter() as expr:
        rows = client.query(settings.milvus_chunk_collection, filter=expr, output_fields=["item_name"],
                            limit=1, consistency_level="Strong", timeout=settings.timeout)
    assert rows
    state = {"rewritten_query": "迅饶网关如何与小米设备通讯，需要哪些配置步骤？",
             "item_names": [rows[0]["item_name"]],
             "retrieval_plan": {"enabled_directions": ["question_vector", "hyde_vector", "web_search"],
                                "rrf_k": 60, "rrf_top_k": 10,
                                "rrf_weights": {"question_vector": 1.0, "hyde_vector": 1.0}}}
    before = deepcopy(state)
    captured = {}
    real_score = NODE.score_documents

    def record_scores(*args, **kwargs):
        value = real_score(*args, **kwargs)
        captured["scored"] = deepcopy(value)
        return value

    builder = StateGraph(WorkflowState)
    for name, function in (("direct", node_search_embedding), ("hyde", node_search_embedding_hyde),
                           ("web", node_web_search_mcp), ("rrf", node_rrf), ("rerank", NODE.node_rerank)):
        builder.add_node(name, function)
    for name in ("direct", "hyde", "web"):
        builder.add_edge(START, name)
    builder.add_edge(["direct", "hyde"], "rrf")
    builder.add_edge(["rrf", "web"], "rerank")
    builder.add_edge("rerank", END)
    with patch.object(NODE, "score_documents", side_effect=record_scores):
        result = await builder.compile().ainvoke(state)
    assert state == before
    assert result["retrieval_results"]["question_vector"]["status"] == "complete"
    assert result["retrieval_results"]["hyde_vector"]["status"] == "complete"
    assert result["web_search_docs"] and result["retrieval_results"]["web_search"]["status"] == "complete"
    expected = NODE.dynamic_top_k(captured["scored"])
    docs, evidence = result["reranked_docs"], result["reranked_chunks"]
    assert 0 < len(docs) <= 10
    assert len(docs) == len(expected) == len(evidence)
    for doc, chunk, selected in zip(docs, evidence, expected):
        original = selected["doc"]
        assert doc["evidence_id"] == original["evidence_id"] == chunk["evidence_id"]
        assert doc["text"] == original["text"] and doc["content"] == original["content"]
        assert doc["score"] == doc["rerank_score"] == chunk["rerank_score"] == selected["score"]
        assert doc["source"] == original["source"]
        if "score" in original:
            assert chunk["score"] == original["score"] == doc["retrieval_score"]
        if doc["source"] == "web":
            assert doc["doc_id"] is None and doc["chunk_id"] is None
            assert doc["url"] == original["url"] and "chunk_id" not in chunk
        else:
            assert doc["chunk_id"] == doc["doc_id"] == original["pk"]
    cached = reranker_utils._cached_model[1]
    assert reranker_utils.load_reranker_model(reranker_utils.load_reranker_config())[1] is cached[1]
    report = {
        "status": "passed", "direct_count": len(result["embedding_chunks"]),
        "hyde_count": len(result["hyde_embedding_chunks"]), "web_count": len(result["web_search_docs"]),
        "rrf_count": len(result["rrf_chunks"]), "scored_count": len(captured["scored"]),
        "selected_count": len(docs), "selected_local": sum(doc["source"] == "local" for doc in docs),
        "selected_web": sum(doc["source"] == "web" for doc in docs),
        "input_unchanged": True, "source_and_content_preserved": True,
        "scores_and_topk_verified": True, "model_instance_reused": True,
        "device": cached[2], "max_topk": NODE.MAX_TOPK, "min_score": NODE.MIN_RELEVANCE_SCORE,
        "score_drop": NODE.SCORE_DROP_THRESHOLD, "remote_database_writes": 0,
        "log_file": str(log_file.relative_to(ROOT)),
    }
    destination = log_file.parent.parent / f"{log_file.stem}_result.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[rerank_live] PASS | 打分=%d | 选入=%d | 本地=%d | Web=%d | 结果=%s",
                report["scored_count"], len(docs), report["selected_local"], report["selected_web"], destination)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    log_file = configure_logging(ROOT / "outputs/rerank_live")
    try:
        asyncio.run(main(log_file))
    except Exception as error:
        print(f"FAIL: {type(error).__name__}（详情见安全日志）")
        raise SystemExit(1) from None
    finally:
        milvus_client.close()
