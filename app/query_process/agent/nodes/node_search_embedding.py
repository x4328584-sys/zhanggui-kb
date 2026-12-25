"""商品范围内的 BGE-M3 双路检索，只读 Milvus 并返回局部状态。"""

from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from dataclasses import replace
import math
from numbers import Integral, Real
from pathlib import Path
from threading import Event, Thread
import time

from dotenv import load_dotenv
from pymilvus import DataType

from kb.import_process.bge_embeddings import encode_bge_texts
from kb.import_process.item_services import ItemRecognitionConfig, load_item_config
from kb.milvus_client import (
    _sdk_operation, build_hybrid_search_requests, hybrid_search, milvus_client,
)
from kb.milvus_filters import build_milvus_string_in_filter
from state import RetrievedChunk, WorkflowState
from app.query_process.tuning import current_query_tuning
from workflow_logging import logger, log_step

# 仅隔离验收任务注入观察函数，不向工作流状态或日志写入查询正文。
search_observer = ContextVar("search_observer", default=None)

TOP_K = 5
RANKER_WEIGHTS = (0.8, 0.2)
OUTPUT_FIELDS = ["pk", "file_title", "item_name", "content", "source_chunk_id", "parent_title", "metadata"]


@log_step
def extract_search_context(state: WorkflowState) -> tuple[str, list[str]]:
    """新字段优先，兼容既有状态；非法过滤条件不能降级为全库搜索。"""
    query = next((state[key] for key in (
        "rewritten_query", "rewritten_question", "original_query", "original_question"
    ) if key in state and (key == "rewritten_query" or state[key] != "")), None)
    if not isinstance(query, str) or not query.strip() or len(query) > 16000:
        raise ValueError("检索问题必须为 1 至 16000 字符的非空文本")
    if "item_names" in state:
        names = state["item_names"]
    else:
        entities = state.get("confirmed_entities", [])
        if not isinstance(entities, list) or any(not isinstance(entity, dict) for entity in entities):
            raise ValueError("confirmed_entities 必须为主体对象列表")
        names = [entity.get("name") for entity in entities]
    if (not isinstance(names, list) or len(names) > 50
            or any(not isinstance(name, str) or not name.strip()
                   or len(name.encode("utf-8")) > 512 for name in names)):
        raise ValueError("item_names 必须为最多 50 项的非空商品名列表")
    names = list(dict.fromkeys(names))
    logger.info("[extract_search_context] 查询字符数=%d | 商品数=%d | 范围=%s",
                len(query.strip()), len(names), "指定商品" if names else "全部生效切片")
    return query.strip(), names


@log_step
def load_search_settings() -> ItemRecognitionConfig:
    """共享导入模型和当前切片集合配置，查询长度上限复用切片上限。"""
    load_dotenv(Path(__file__).resolve().parents[4] / ".env", override=False)
    settings = load_item_config()
    if settings.embedding_backend != "bge_m3" or not settings.bge_model_path or not settings.milvus_uri:
        raise ValueError("检索需要配置本地 BGE-M3 模型和 MILVUS_URI")
    # 问题可能长于商品名；编码器超长时明确拒绝，禁止静默截断。
    return replace(settings, bge_max_length=settings.bge_chunk_max_length)


@contextmanager
def search_stage(stage: str, *, node_name: str = "node_search_embedding"):
    """模型加载与推理等待每 15 秒报告一次，不输出输入和模型内容。"""
    stopped, started = Event(), time.monotonic()

    def report():
        while not stopped.wait(15):
            logger.info("[%s] 阶段=%s | 处理中 | 耗时=%.1fs",
                        node_name, stage, time.monotonic() - started)

    worker = Thread(target=copy_context().run, args=(report,), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stopped.set()
        worker.join()


@log_step
def inspect_search_collection(client, settings: ItemRecognitionConfig, dimension: int) -> str:
    """只读检查字段、维度及实际索引；不创建集合或修改旧数据。"""
    name, timeout = settings.milvus_chunk_collection, settings.timeout
    with _sdk_operation("inspect_search_collection"):
        schema = client.describe_collection(name, timeout=timeout)
        fields = {field["name"]: field for field in schema.get("fields", [])}
        required = {"pk", "file_title", "item_name", "content", "metadata", "dense", "sparse"}
        if not required <= fields.keys():
            raise ValueError("切片集合缺少检索必需字段")
        if (fields["pk"].get("type") != DataType.INT64 or not fields["pk"].get("is_primary")
                or fields["dense"].get("type") != DataType.FLOAT_VECTOR
                or fields["sparse"].get("type") != DataType.SPARSE_FLOAT_VECTOR
                or int(fields["dense"].get("params", {}).get("dim", 0)) != dimension):
            raise ValueError("切片集合主键或向量类型、维度不兼容")
        indexes = {}
        for index in client.list_indexes(name, timeout=timeout):
            spec = client.describe_index(name, index, timeout=timeout)
            indexes[spec.get("field_name")] = spec
        dense_metric = indexes.get("dense", {}).get("metric_type")
        if dense_metric not in {"COSINE", "IP"} or indexes.get("sparse", {}).get("metric_type") != "IP":
            raise ValueError("检索需要 Dense COSINE/IP 与 Sparse IP 索引")
    logger.info("[inspect_search_collection] 集合=%s | 维度=%d | Dense=%s | Sparse=IP",
                name, dimension, dense_metric)
    if dense_metric == "IP":
        logger.info("[inspect_search_collection] 兼容已有IP索引 | 项目BGE-M3稠密向量已单位化")
    return dense_metric


@log_step
def normalize_search_hits(result, collection_name: str, item_names: list[str], *,
                          direction: str = "question_vector") -> list[RetrievedChunk]:
    """转换为统一证据，增强模式只保留章节定位所需的白名单字段。"""
    if direction not in {"question_vector", "hyde_vector"}:
        raise ValueError("不支持的向量召回方向")
    if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], list):
        raise ValueError("混合检索响应应包含一个查询结果列表")
    chunks, seen = [], set()
    tuning = current_query_tuning()
    limit = tuning.branch_top_k if tuning else TOP_K
    for hit in result[0][:limit]:
        if not isinstance(hit, dict) or not isinstance(hit.get("entity"), dict):
            raise ValueError("检索结果格式无效")
        entity = hit["entity"]
        pk = hit.get("id", entity.get("pk"))
        score = hit.get("distance", hit.get("score"))
        if (isinstance(pk, bool) or not isinstance(pk, Integral)
                or not -(2**63) <= pk < 2**63
                or isinstance(score, bool) or not isinstance(score, Real) or not math.isfinite(score)
                or any(not isinstance(entity.get(key), str) or not entity[key].strip()
                       for key in ("file_title", "item_name", "content"))):
            raise ValueError("检索命中缺少有效主键、文本或得分")
        if entity.get("pk", pk) != pk or (item_names and entity["item_name"] not in item_names):
            raise ValueError("检索命中的主键或商品范围不一致")
        if pk in seen:
            continue
        seen.add(pk)
        chunk: RetrievedChunk = {
            "evidence_id": f"milvus:{collection_name}:{int(pk)}", "source_type": "milvus",
            "collection_name": collection_name, "pk": int(pk),
            "file_title": entity["file_title"], "item_name": entity["item_name"], "content": entity["content"],
            "score": float(score), "score_type": "weighted_hybrid",
            "retrieval_directions": [direction],
            "source_ranks": {direction: len(chunks) + 1},
            "source_scores": {direction: float(score)},
        }
        for key in ("source_chunk_id", "parent_title"):
            if isinstance(entity.get(key), str):
                chunk[key] = entity[key]
        metadata = entity.get("metadata", {})
        if isinstance(metadata, dict) and isinstance(metadata.get("import_version"), str):
            chunk["import_version"] = metadata["import_version"]
            if tuning and (tuning.manual_context or getattr(tuning, "retrieval32", False)):
                from app.query_process.manual_context import project_metadata
                chunk["metadata"] = project_metadata(metadata)
        chunks.append(chunk)
    logger.info("[normalize_search_hits] 输出数量=%d | 目标TopK=%d", len(chunks), limit)
    return chunks


@log_step
def perform_embedding_search(query: str, names: list[str], settings: ItemRecognitionConfig, *,
                             direction: str = "question_vector") -> dict:
    """共享双路检索，不读取或修改全局状态，证据始终来自 Milvus。"""
    if direction not in {"question_vector", "hyde_vector"}:
        raise ValueError("不支持的向量召回方向")
    node_name = "node_search_embedding_hyde" if direction == "hyde_vector" else "node_search_embedding"
    logger.info("[perform_embedding_search] 方向=%s | 阶段=生成双向量", direction)
    with search_stage("BGE-M3查询编码", node_name=node_name):
        vectors = encode_bge_texts([query], settings)
    if (not isinstance(vectors, dict) or not isinstance(vectors.get("dense"), list)
            or not isinstance(vectors.get("sparse"), list)
            or len(vectors["dense"]) != 1 or len(vectors["sparse"]) != 1):
        raise ValueError("查询编码必须返回一组 Dense/Sparse 向量")
    dense, sparse = vectors["dense"][0], vectors["sparse"][0]
    if len(dense) != settings.embedding_dimension:
        raise ValueError("查询向量维度与配置不一致")
    client = milvus_client.get_client(settings)
    metric = inspect_search_collection(client, settings, len(dense))
    chunks = search_encoded(client, settings, names, dense, sparse, metric, direction=direction)
    observe = search_observer.get()
    if observe is not None:
        observe(direction, tuple(names), query)
    return {"chunks": chunks, "dense": list(dense), "sparse": dict(sparse)}


@log_step
def search_encoded(client, settings, names, dense, sparse, metric, *, direction="question_vector"):
    """两条向量分支共享的 Milvus 查询。初筛和融合返回分别截断，评测可复用同一份编码。"""
    if direction not in {"question_vector", "hyde_vector"}:
        raise ValueError("不支持的向量召回方向")
    expr = build_milvus_string_in_filter("item_name", names) if names else None
    tuning = current_query_tuning()
    limit = tuning.branch_top_k if tuning else TOP_K
    dense_k, sparse_k = tuning.candidate_limits if tuning else (limit, limit)
    weights = tuning.ranker_weights if tuning else RANKER_WEIGHTS
    requests = build_hybrid_search_requests(dense, sparse, dense_params={"metric_type": metric},
        sparse_params={"metric_type": "IP"}, expr=expr, limit=limit,
        dense_limit=dense_k, sparse_limit=sparse_k)
    logger.info("[search_encoded] 方向=%s | 商品数=%d | 初筛=%d/%d | 融合返回=%d | 权重=%s | 版本过滤=启用",
                direction, len(names), dense_k, sparse_k, limit, weights)
    if tuning and tuning.branch_fusion != "weighted":
        from app.query_process.branch_fusion import branch_search
        result = branch_search(client, settings, requests, weights, OUTPUT_FIELDS, limit, tuning.branch_fusion)
        chunks = normalize_search_hits(result, settings.milvus_chunk_collection, names, direction=direction)
        return [dict(chunk, score_type=tuning.branch_fusion) for chunk in chunks]
    result = hybrid_search(client, settings.milvus_chunk_collection, requests,
        ranker_weights=weights, norm_score=True, limit=limit, output_fields=OUTPUT_FIELDS,
        timeout=settings.timeout, version_settings=settings)
    if result is None:
        raise RuntimeError("Milvus 检索失败，请检查连接、集合和生效版本登记；未返回成功结果")
    return normalize_search_hits(result, settings.milvus_chunk_collection, names, direction=direction)


@log_step
def node_search_embedding(state: WorkflowState) -> dict:
    """提取上下文→双向量→安全过滤→加权召回→局部回填，显式 stub 保持离线。"""
    started = time.monotonic()
    query, names = extract_search_context(state)
    directions = state.get("retrieval_plan", {}).get("enabled_directions", ["question_vector"])
    if "question_vector" not in directions or state.get("query_execution_mode") == "stub":
        code = "DIRECTION_DISABLED" if "question_vector" not in directions else "STUB_NOT_IMPLEMENTED"
        logger.info("[node_search_embedding] 分支=%s | 跳过真实检索 | 数量=0", code)
        return {"embedding_chunks": [], "query_dense_vector": [], "query_sparse_vector": {},
                "query_node_trace": ["node_search_embedding"],
                "retrieval_results": {"question_vector": {
                    "query": query, "chunks": [], "status": "skipped", "error_code": code}}}
    settings = load_search_settings()
    result = perform_embedding_search(query, names, settings)
    chunks = result["chunks"]
    logger.info("[node_search_embedding] 检索完成 | 结果数=%d | 输出=embedding_chunks,question_vector | 耗时=%.2fs",
                len(chunks), time.monotonic() - started)
    return {
        "embedding_chunks": chunks, "query_dense_vector": result["dense"], "query_sparse_vector": result["sparse"],
        "query_node_trace": ["node_search_embedding"],
        "retrieval_results": {"question_vector": {
            "query": query, "chunks": deepcopy(chunks), "status": "complete",
            "elapsed_seconds": time.monotonic() - started}},
    }


__all__ = ["node_search_embedding"]
