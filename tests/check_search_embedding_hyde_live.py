"""真实 HyDE 只读验收：一次文本模型调用，复用同一 BGE-M3 模型检索。"""

from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.query_process.agent.nodes.node_search_embedding import load_search_settings, node_search_embedding
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from kb.import_process.bge_embeddings import load_bge_model
from kb.milvus_client import milvus_client
from kb.milvus_versions import VersionRegistry
from state import merge_retrieval_results
from workflow_logging import configure_logging, logger


def main():
    log = configure_logging(ROOT / "outputs" / "search_embedding_hyde_live")
    settings = load_search_settings()
    client = milvus_client.get_client(settings)
    registry = VersionRegistry(settings)
    registry.bootstrap(client)
    with registry.search_filter() as expr:
        rows = client.query(settings.milvus_chunk_collection, filter=expr, output_fields=["item_name"],
                            limit=1, consistency_level="Strong", timeout=settings.timeout)
    assert rows, "需要已有生效切片才能完成真实检索验收"
    name = rows[0]["item_name"]
    state = {"rewritten_query": "迅饶网关如何与小米设备通讯，需要哪些配置步骤？", "item_names": [name]}
    direct = node_search_embedding(state)
    state.update(direct)
    before = deepcopy(state)
    result = node_search_embedding_hyde(state)
    assert state == before
    assert result["retrieval_results"]["hyde_vector"]["status"] == "complete"
    assert result["hypothetical_answer"] and 0 < len(result["hyde_chunks"]) <= 5
    assert "query_dense_vector" not in result and "embedding_chunks" not in result and "answer" not in result
    assert len(result["hyde_dense_vector"]) == 1024 and result["hyde_sparse_vector"]
    merged = merge_retrieval_results(state["retrieval_results"], result["retrieval_results"])
    assert merged["question_vector"] == state["retrieval_results"]["question_vector"]
    assert merged["hyde_vector"]["chunks"] == result["hyde_chunks"]
    with registry.search_filter() as expr:
        for chunk in result["hyde_chunks"]:
            assert chunk["source_type"] == "milvus" and chunk["item_name"] == name
            assert chunk["retrieval_directions"] == ["hyde_vector"]
            assert set(chunk["source_ranks"]) == {"hyde_vector"}
            evidence = client.query(settings.milvus_chunk_collection,
                filter=f"({expr}) and pk == {chunk['pk']}", output_fields=["pk", "content"],
                consistency_level="Strong", timeout=settings.timeout)
            assert len(evidence) == 1 and evidence[0]["content"] == chunk["content"]
    cache = load_bge_model.cache_info()
    assert cache.misses == 1 and cache.hits >= 1
    report = ROOT / "outputs" / "search_embedding_hyde_live" / "result.json"
    summary = {"status": "complete", "hypothetical_chars": len(result["hypothetical_answer"]),
               "direct_count": len(direct["embedding_chunks"]), "hyde_count": len(result["hyde_chunks"]),
               "hyde_seconds": result["retrieval_results"]["hyde_vector"]["elapsed_seconds"],
               "model_loads": cache.misses, "model_reuses": cache.hits,
               "all_hits_verified_active": True, "input_unchanged": True, "log": str(log)}
    report.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[hyde_live_check] 验收通过 | 直接召回=%d | HyDE=%d | 模型加载=%d | 复用=%d | 输出=%s",
                summary["direct_count"], summary["hyde_count"], cache.misses, cache.hits, report)
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"FAIL: {type(error).__name__}（详情见脱敏日志，不输出异常原文）")
        raise SystemExit(1) from None
    finally:
        milvus_client.close()
