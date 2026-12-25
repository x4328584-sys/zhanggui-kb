"""两路向量召回的带权 RRF：只使用排名，不混用原始相似度。"""

import asyncio
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import math
from numbers import Integral, Real
import os
from pathlib import Path
import time

from dotenv import load_dotenv

from state import WorkflowState
from workflow_logging import logger, log_step

DIRECTIONS = ("question_vector", "hyde_vector")


def _valid_weight(value) -> bool:
    return (isinstance(value, Real) and not isinstance(value, bool)
            and 0 <= value <= 1_000_000 and math.isfinite(value))


@dataclass(frozen=True)
class RRFConfig:
    k: int = 60
    top_k: int = 10
    question_weight: float = 1.0
    hyde_weight: float = 1.0

    def __post_init__(self):
        if type(self.k) is not int or not 0 <= self.k <= 1_000_000:
            raise ValueError("RRF k 必须为 0 至 1000000 的整数")
        if type(self.top_k) is not int or not 1 <= self.top_k <= 1000:
            raise ValueError("RRF TopK 必须为 1 至 1000 的整数")
        if not all(_valid_weight(value) for value in (self.question_weight, self.hyde_weight)):
            raise ValueError("RRF 权重必须为 0 至 1000000 的有限数值")
        if self.question_weight + self.hyde_weight == 0:
            raise ValueError("RRF 至少需要一路正权重")


@lru_cache(maxsize=1)
def _load_rrf_env():
    load_dotenv(Path(__file__).resolve().parents[4] / ".env", override=False)


@log_step
def load_rrf_config(state: WorkflowState) -> RRFConfig:
    """默认值 → .env → 本次 retrieval_plan；权重不自动归一化。"""
    _load_rrf_env()
    plan = state.get("retrieval_plan", {})
    if not isinstance(plan, dict):
        raise ValueError("retrieval_plan 必须为字典")
    weights = plan.get("rrf_weights", {})
    if not isinstance(weights, dict) or set(weights) - set(DIRECTIONS):
        raise ValueError("RRF 权重仅支持 question_vector 和 hyde_vector")
    config = RRFConfig(
        k=plan["rrf_k"] if "rrf_k" in plan else int(os.getenv("RRF_K") or "60"),
        top_k=plan["rrf_top_k"] if "rrf_top_k" in plan else int(os.getenv("RRF_TOP_K") or "10"),
        question_weight=(weights["question_vector"] if "question_vector" in weights
                         else float(os.getenv("RRF_QUESTION_WEIGHT") or "1")),
        hyde_weight=(weights["hyde_vector"] if "hyde_vector" in weights
                     else float(os.getenv("RRF_HYDE_WEIGHT") or "1")),
    )
    logger.info("[load_rrf_config] k=%d | TopK=%d | Embedding权重=%g | HyDE权重=%g",
                config.k, config.top_k, config.question_weight, config.hyde_weight)
    return config


def _hit_field(hit, name):
    getter = getattr(hit, "get", None)
    if callable(getter):
        try:
            value = getter(name)
        except (KeyError, AttributeError):
            value = None
        if value is not None:
            return value
    return getattr(hit, name, None)


def _chunk_key(chunk: dict) -> tuple:
    """数据库主键优先；集合参与身份，避免不同集合的相同 pk 被合并。"""
    identifier = chunk.get("pk")
    if identifier is None:
        identifier = chunk.get("chunk_id")
    if isinstance(identifier, Integral) and not isinstance(identifier, bool):
        identifier = int(identifier)
    elif not isinstance(identifier, str) or not identifier.strip():
        raise ValueError("切片需要非空字符串或整数主键")
    collection = chunk.get("collection_name", "")
    if not isinstance(collection, str) or (collection and not collection.strip()):
        raise ValueError("集合名称必须为字符串")
    return collection, identifier


@log_step
def parse_milvus_results(results) -> list[dict]:
    """兼容 entity 字典、Hit 对象、实体字典和独立 ID，统一包含 chunk_id。"""
    if results is None:
        return []
    rows = results if isinstance(results, (list, tuple)) else [results]
    if len(rows) == 1 and isinstance(rows[0], (list, tuple)):
        rows = rows[0]  # MilvusClient.search 单查询返回 [[hit, ...]]。
    entities = []
    for hit in rows:
        if isinstance(hit, (str, Integral)) and not isinstance(hit, bool):
            entity = {"chunk_id": int(hit) if isinstance(hit, Integral) else hit}
        else:
            inner = _hit_field(hit, "entity")
            source = inner if inner is not None else hit
            if not isinstance(source, Mapping):
                converter = getattr(source, "to_dict", None)
                source = converter() if callable(converter) else None
            if not isinstance(source, Mapping):
                raise ValueError("切片结果必须为实体、Hit 或字符串/整数 ID")
            entity = deepcopy(dict(source))
            outer_id = _hit_field(hit, "id")
            if inner is not None and outer_id is not None:
                if entity.get("pk") is not None and entity["pk"] != outer_id:
                    raise ValueError("检索包装层与实体主键不一致")
                # entity 中的 chunk_id 可能是文件内编号，外层 id 才是数据库主键。
                entity["pk"] = outer_id
            if entity.get("chunk_id") is None:
                identifier = entity.get("pk", entity.get("id"))
                if identifier is None:
                    identifier = _hit_field(hit, "id")
                if identifier is None:
                    identifier = _hit_field(hit, "pk")
                entity["chunk_id"] = identifier
            # 包装层的集合/分数补到实体中；原始分数只留作溯源，不参与 RRF。
            if not entity.get("collection_name"):
                collection = _hit_field(hit, "collection_name")
                if collection is not None:
                    entity["collection_name"] = collection
            if "score" not in entity:
                score = _hit_field(hit, "distance")
                if score is None:
                    score = _hit_field(hit, "score")
                if score is not None:
                    entity["score"] = score
        _chunk_key(entity)
        _chunk_key({"chunk_id": entity.get("chunk_id")})
        if isinstance(entity["chunk_id"], Integral):
            entity["chunk_id"] = int(entity["chunk_id"])
        if isinstance(entity.get("pk"), Integral):
            entity["pk"] = int(entity["pk"])
        entities.append(entity)
    logger.info("[parse_milvus_results] 标准化完成 | 输入数=%d | 输出数=%d", len(rows), len(entities))
    return entities


@log_step
def extract_rrf_sources(state: WorkflowState) -> dict[str, list]:
    """分支状态优先；失败/跳过不回退到遗留切片，仅缺少分支时读列表别名。"""
    branches, plan = state.get("retrieval_results", {}), state.get("retrieval_plan", {})
    if not isinstance(branches, dict) or not isinstance(plan, dict):
        raise ValueError("检索结果与检索计划必须为字典")
    enabled = plan.get("enabled_directions", list(DIRECTIONS))
    if not isinstance(enabled, list) or any(not isinstance(value, str) for value in enabled):
        raise ValueError("启用方向必须为字符串列表")
    sources = {}
    for direction, aliases in (("question_vector", ("embedding_chunks",)),
                               ("hyde_vector", ("hyde_embedding_chunks", "hyde_chunks"))):
        if direction not in enabled:
            rows, reason = [], "disabled"
        elif direction in branches:
            branch = branches[direction]
            if not isinstance(branch, dict) or branch.get("status") not in {"complete", "failed", "skipped"}:
                raise ValueError("RRF 上游分支状态无效")
            reason = branch["status"]
            rows = branch.get("chunks") if reason == "complete" else []
        else:
            rows = next((state[name] for name in aliases if name in state), [])
            reason = "alias" if any(name in state for name in aliases) else "missing"
        if not isinstance(rows, (list, tuple)):
            raise ValueError("RRF 上游切片必须为列表")
        sources[direction] = rows
        logger.info("[extract_rrf_sources] 方向=%s | 分支=%s | 输入数=%d", direction, reason, len(rows))
    return sources


def _check_same_document(target: dict, candidate: dict):
    for name in ("content", "file_title", "item_name", "import_version"):
        if (name in target and name in candidate and target[name] != candidate[name]):
            raise ValueError("同一切片的内容或版本不一致")


def _validate_provenance(chunk: dict):
    for name in ("source_ranks", "source_scores"):
        if name not in chunk:
            continue
        values = chunk[name]
        if not isinstance(values, dict) or any(not isinstance(key, str) or not key for key in values):
            raise ValueError("切片来源排名与分数必须为字典")
        for value in values.values():
            if name == "source_ranks":
                valid = isinstance(value, Integral) and not isinstance(value, bool) and value > 0
            else:
                valid = isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)
            if not valid:
                raise ValueError("切片来源排名或分数无效")
    if "retrieval_directions" in chunk and (not isinstance(chunk["retrieval_directions"], list)
            or any(not isinstance(value, str) or not value for value in chunk["retrieval_directions"])):
        raise ValueError("切片检索方向必须为字符串列表")


def _merge_document(target: dict, candidate: dict):
    """同一实体的内容不得冲突；合并排名与分数溯源，不改写已有正文。"""
    _check_same_document(target, candidate)
    for name, value in candidate.items():
        if name not in target:
            target[name] = deepcopy(value)
    for field in ("source_ranks", "source_scores"):
        if field in candidate:
            target.setdefault(field, {}).update(deepcopy(candidate[field]))
    if "retrieval_directions" in candidate:
        target["retrieval_directions"] = list(dict.fromkeys(
            target.get("retrieval_directions", []) + candidate["retrieval_directions"]))


@log_step
def weighted_rrf(source_weights: list[tuple[list[dict], float]], k: int = 60,
                 max_results: int | None = None) -> list[tuple[dict, float]]:
    """按 weight/(k+pos) 融合，pos 从1开始；返回 (文档, 分数)，不修改输入。"""
    if not isinstance(source_weights, list):
        raise ValueError("source_weights 必须为列表")
    if type(k) is not int or not 0 <= k <= 1_000_000:
        raise ValueError("RRF k 必须为非负整数且不超过1000000")
    if max_results is not None and (type(max_results) is not int or not 0 <= max_results <= 1000):
        raise ValueError("max_results 必须为 None 或 0 至1000 的整数")
    score_map, documents, duplicate_count, input_count = {}, {}, 0, 0
    for source_index, pair in enumerate(source_weights, 1):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("每路输入必须为 (文档列表, 权重)")
        chunks, weight = pair
        if not isinstance(chunks, list) or not _valid_weight(weight):
            raise ValueError("来源文档必须为列表，权重必须为非负有限数值")
        input_count += len(chunks)
        if weight == 0:
            logger.info("[weighted_rrf] 来源序号=%d | 权重=0 | 跳过计分", source_index)
            continue
        seen = set()
        for pos, chunk in enumerate(chunks, 1):
            if not isinstance(chunk, dict):
                raise ValueError("请先将检索结果标准化为实体字典")
            chunk_id = _chunk_key(chunk)
            _validate_provenance(chunk)
            if chunk_id in seen:
                _check_same_document(documents[chunk_id], chunk)
                duplicate_count += 1
                continue
            if chunk_id in documents:
                _merge_document(documents[chunk_id], chunk)
            else:
                documents[chunk_id] = deepcopy(chunk)
            seen.add(chunk_id)
            score_map[chunk_id] = score_map.get(chunk_id, 0.0) + 1.0 / (k + pos) * weight
        logger.info("[weighted_rrf] 来源序号=%d | 输入数=%d | 有效唯一数=%d | 权重=%g",
                    source_index, len(chunks), len(seen), weight)
    # Python 稳定排序：同分保留首次出现次序，固定 Embedding 在 HyDE 前。
    ordered = sorted(score_map, key=lambda identity: -score_map[identity])
    if max_results is not None:
        ordered = ordered[:max_results]
    logger.info("[weighted_rrf] 输入总数=%d | 路内重复数=%d | 去重总数=%d | 返回数=%d | k=%d",
                input_count, duplicate_count, len(score_map), len(ordered), k)
    return [(documents[identity], score_map[identity]) for identity in ordered]


@log_step
def node_rrf(state: WorkflowState) -> dict:
    """提取两路→标准化→分配权重→融合→TopK→局部回填两个兼容字段。"""
    started = time.monotonic()
    sources = extract_rrf_sources(state)
    count = sum(len(rows) for rows in sources.values())
    logger.info("[node_rrf] 本地候选数=%d | 融合来源=Embedding,HyDE", count)
    empty = {"rrf_chunks": [], "retrieved_chunks": [], "query_node_trace": ["node_rrf"]}
    if state.get("query_execution_mode") == "stub":
        logger.info("[node_rrf] 分支=显式骨架测试 | 跳过实际融合 | 输出数=0")
        return empty
    config = load_rrf_config(state)
    source_weights = []
    for direction, weight in zip(DIRECTIONS, (config.question_weight, config.hyde_weight)):
        chunks = parse_milvus_results(sources[direction]) if weight else []
        for rank, chunk in enumerate(chunks, 1):
            chunk["source_ranks"] = {direction: rank}
            chunk["retrieval_directions"] = [direction]
            score = chunk.get("score")
            chunk["source_scores"] = ({direction: float(score)} if isinstance(score, Real)
                and not isinstance(score, bool) and math.isfinite(score) else {})
        source_weights.append((chunks, weight))
    ranked = weighted_rrf(source_weights, k=config.k, max_results=config.top_k)
    fused = [{**document, "rrf_score": float(score)} for document, score in ranked]
    logger.info("[node_rrf] 融合完成 | 结果数=%d | TopK=%d | 输出=rrf_chunks,retrieved_chunks | 耗时=%.3fs",
                len(fused), config.top_k, time.monotonic() - started)
    return {**empty, "rrf_chunks": deepcopy(fused), "retrieved_chunks": deepcopy(fused)}


async def node_rrf_async(state: WorkflowState) -> dict:
    """首轮配置读取和超大候选列表交给线程，常规小池直接在事件循环融合。"""
    if state.get("query_execution_mode") != "stub" and not _load_rrf_env.cache_info().currsize:
        await asyncio.to_thread(_load_rrf_env)
    if sum(len(state.get(k) or []) for k in ("embedding_chunks", "hyde_embedding_chunks")) > 64:
        return await asyncio.to_thread(node_rrf, state)
    return node_rrf(state)


__all__ = ["node_rrf", "node_rrf_async", "parse_milvus_results", "weighted_rrf", "RRFConfig", "load_rrf_config", "extract_rrf_sources"]
