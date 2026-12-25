"""真实 BGE-M3 + Milvus 只读验收，不新增、更新或删除远程记录。"""

from copy import deepcopy
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.query_process.agent.nodes.node_search_embedding import load_search_settings, node_search_embedding
from kb.import_process.bge_embeddings import load_bge_model
from kb.milvus_client import milvus_client
from kb.milvus_versions import VersionRegistry
from workflow_logging import configure_logging, logger


def main():
    log = configure_logging(ROOT / "outputs" / "search_embedding_live")
    settings = load_search_settings()
    client = milvus_client.get_client(settings)
    registry = VersionRegistry(settings)
    registry.bootstrap(client)
    with registry.search_filter() as expr:
        existing = client.query(settings.milvus_chunk_collection, filter=expr,
            output_fields=["item_name"], limit=1, consistency_level="Strong", timeout=settings.timeout)
    if not existing:
        raise ValueError("真实验收需要至少一条已发布切片")
    name = existing[0]["item_name"]
    results = []
    inputs = [
        {"rewritten_query": "迅饶网关如何与小米设备通讯？", "item_names": []},
        {"rewritten_query": "如何连接设备并完成通讯配置？", "item_names": [name]},
        {"rewritten_query": "如何配置设备？", "item_names": ["__missing_" + uuid4().hex]},
    ]
    for index, state in enumerate(inputs):
        before = deepcopy(state)
        result = node_search_embedding(state)
        assert state == before
        branch = result["retrieval_results"]["question_vector"]
        chunks = result["embedding_chunks"]
        assert branch["status"] == "complete" and branch["chunks"] == chunks
        assert len(chunks) <= 5 and len(result["query_dense_vector"]) == 1024
        assert result["query_sparse_vector"]
        if index < 2:
            assert chunks, "预期已发布数据可被召回"
        else:
            assert chunks == [], "不存在的商品不能退化为全库搜索"
        if index == 1:
            assert all(chunk["item_name"] == name for chunk in chunks)
        with registry.search_filter() as active_expr:
            for chunk in chunks:
                rows = client.query(settings.milvus_chunk_collection,
                    filter=f"({active_expr}) and pk == {chunk['pk']}",
                    output_fields=["pk"], timeout=settings.timeout, consistency_level="Strong")
                assert len(rows) == 1, "检索返回了非生效版本"
        results.append({"case": ["all_active", "item_filtered", "no_match"][index],
                        "count": len(chunks), "elapsed_seconds": branch["elapsed_seconds"]})
        print(f"PASS: case={results[-1]['case']} count={len(chunks)} active_version_only=true")
    cache = load_bge_model.cache_info()
    assert cache.misses == 1 and cache.hits >= 2
    report = ROOT / "outputs" / "search_embedding_live" / "result.json"
    report.write_text(json.dumps({"cases": results, "model_loads": cache.misses,
                                 "model_reuses": cache.hits, "log": str(log)}, indent=2), encoding="utf-8")
    logger.info("[search_embedding_live] 完成 | 真实检查组=3 | 模型加载=%d | 模型复用=%d | 结果=%s",
                cache.misses, cache.hits, report)
    print("PASS: 模型只初始化一次，三个查询均返回局部状态；远程数据未修改")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"FAIL: {type(error).__name__}（检查脱敏日志；未打印原始异常）")
        raise SystemExit(1) from None
    finally:
        milvus_client.close()
