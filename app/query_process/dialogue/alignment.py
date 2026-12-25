"""只读主体对齐：标准名/别名优先，BGE 混合召回提供有限候选。"""

from dataclasses import dataclass
import math
from numbers import Real
import os
from pathlib import Path

from dotenv import load_dotenv
from pymilvus import DataType

from app.query_process.agent.nodes.node_search_embedding import search_stage
from kb.import_process.bge_embeddings import encode_bge_texts
from kb.import_process.item_services import ItemRecognitionConfig, item_collection_schema, load_item_config
from kb.import_process.node_item_name_recognition import normalize_item_name
from kb.milvus_client import _sdk_operation, build_hybrid_search_requests, hybrid_search, milvus_client
from kb.milvus_filters import build_milvus_string_eq_filter, escape_milvus_string
from workflow_logging import logger, log_step

ROOT = Path(__file__).resolve().parents[3]
TOP_K = 3
EXACT_LIMIT = 64
OUTPUT_FIELDS = ["id", "item_id", "item_name", "metadata"]
RANKER_WEIGHTS = (0.8, 0.2)


@dataclass(frozen=True)
class AlignmentConfig:
    """WeightedRanker 分数阈值及领先差，二者都不是概率阈值。"""

    min_score: float = 0.78
    min_margin: float = 0.08

    def __post_init__(self):
        for value in (self.min_score, self.min_margin):
            if type(value) not in {int, float} or not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError("主体对齐阈值必须为 0 至 1 的有限数值")


@log_step
def load_alignment_config() -> tuple[ItemRecognitionConfig, AlignmentConfig]:
    """使用导入模型与主体集合原配置，保留客户端单例所需的连接参数一致性。"""
    load_dotenv(ROOT / ".env", override=False)
    try:
        settings = load_item_config()
        config = AlignmentConfig(
            min_score=float((os.getenv("INTENT_ITEM_MIN_SCORE") or "0.78").strip()),
            min_margin=float((os.getenv("INTENT_ITEM_MIN_MARGIN") or "0.08").strip()),
        )
    except (ValueError, TypeError):
        raise ValueError("主体对齐配置无效，请检查共享向量设置与 INTENT_ITEM_* 参数") from None
    if settings.embedding_backend != "bge_m3" or not settings.bge_model_path or not settings.milvus_uri:
        raise ValueError("主体对齐需要本地 BGE-M3 与 Milvus 主体集合配置")
    logger.info("[load_alignment_config] 自动对齐阈值=%.3f | 领先差=%.3f | TopK=%d",
                config.min_score, config.min_margin, TOP_K)
    return settings, config


@log_step
def inspect_item_collection(client, settings: ItemRecognitionConfig) -> str:
    """只读校验主体集合模型指纹、主键、字段类型/维度与 Dense/Sparse 索引。"""
    with _sdk_operation("inspect_item_collection"):
        schema = client.describe_collection(settings.milvus_collection, timeout=settings.timeout)
        if not isinstance(schema, dict) or schema.get("description") != item_collection_schema(settings)["description"]:
            raise ValueError("主体集合模型指纹不一致，不能自动对齐")
        fields = {entry["name"]: entry for entry in schema.get("fields", [])}
        expected = {"id": DataType.VARCHAR, "item_id": DataType.VARCHAR, "item_name": DataType.VARCHAR,
                    "metadata": DataType.JSON, "dense": DataType.FLOAT_VECTOR, "sparse": DataType.SPARSE_FLOAT_VECTOR}
        if any(fields.get(name, {}).get("type") != datatype for name, datatype in expected.items()):
            raise ValueError("主体集合缺少必需字段或类型不兼容")
        if (fields["id"].get("is_primary") is not True
                or schema.get("auto_id", schema.get("autoID", False)) is not False
                or int(fields["dense"].get("params", {}).get("dim", 0)) != settings.embedding_dimension):
            raise ValueError("主体集合主键或向量维度不兼容")
        indexes = {}
        for name in client.list_indexes(settings.milvus_collection, timeout=settings.timeout):
            spec = client.describe_index(settings.milvus_collection, name, timeout=settings.timeout)
            indexes[spec.get("field_name")] = spec
        metric = indexes.get("dense", {}).get("metric_type")
        if metric not in {"IP", "COSINE"} or indexes.get("sparse", {}).get("metric_type") != "IP":
            raise ValueError("主体集合需要 Dense IP/COSINE 与 Sparse IP 索引")
    logger.info("[inspect_item_collection] 只读校验通过 | 维度=%d | Dense=%s | Sparse=IP",
                settings.embedding_dimension, metric)
    return metric


@log_step
def normalize_item_entities(rows: list, query_name: str, method: str) -> list[dict]:
    """按主体 item_id 汇总多文档命中，保留服务端标准名和安全白名单字段。"""
    if not isinstance(rows, list) or method not in {"exact", "alias", "hybrid"}:
        raise ValueError("主体命中格式或匹配方式无效")
    query = normalize_item_name(query_name)
    entities = {}
    for row in rows:
        entity = row.get("entity") if isinstance(row, dict) and method == "hybrid" else row
        if not isinstance(entity, dict):
            raise ValueError("主体记录必须为字典")
        entity_id, name = entity.get("item_id"), entity.get("item_name")
        if (not isinstance(entity_id, str) or not 0 < len(entity_id) <= 64
                or any(ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF for char in entity_id)
                or not isinstance(name, str) or len(name) > 128 or normalize_item_name(name) != name):
            raise ValueError("主体记录缺少有效标准标识和名称")
        metadata = entity.get("metadata", {})
        aliases = metadata.get("aliases", []) if isinstance(metadata, dict) else None
        if (not isinstance(aliases, list) or len(aliases) > 50
                or any(not isinstance(alias, str) or not 0 < len(alias) <= 128 for alias in aliases)):
            raise ValueError("主体别名元数据格式无效")
        aliases = list(dict.fromkeys(normalize_item_name(alias) for alias in aliases))
        if (method == "exact" and name != query) or (method == "alias" and query not in aliases):
            raise ValueError("主体查询结果不满足指定过滤条件")
        current = {"entity_id": entity_id, "name": name, "source": "milvus", "query_name": query_name,
                   "aliases": aliases[:10], "match_method": method,
                   "score_type": "weighted_hybrid" if method == "hybrid" else ("exact_name" if method == "exact" else "exact_alias")}
        if method == "hybrid":
            score = row.get("distance", row.get("score"))
            if isinstance(score, bool) or not isinstance(score, Real) or not math.isfinite(score):
                raise ValueError("混合主体检索得分无效")
            if not 0 <= score <= 1.000001:
                raise ValueError("主体混合得分与已配置的归一化加权策略不兼容")
            current["score"] = float(score)
        previous = entities.get(entity_id)
        if previous is not None:
            if previous["name"] != name:
                raise ValueError("同一主体标识存在冲突的标准名称")
            aliases = list(dict.fromkeys([*previous["aliases"], *current["aliases"]]))[:10]
            if method != "hybrid" or previous["score"] >= current["score"]:
                previous["aliases"] = aliases
                continue
            current["aliases"] = aliases
        entities[entity_id] = current
    results = list(entities.values())
    results.sort(key=(lambda entity: (-entity["score"], entity["entity_id"])) if method == "hybrid"
                 else (lambda entity: entity["entity_id"]))
    logger.info("[normalize_item_entities] 方式=%s | 命中记录=%d | 独立主体=%d", method, len(rows), len(results))
    return results


@log_step
def query_item_entities(client, settings: ItemRecognitionConfig, query_name: str,
                        method: str) -> tuple[list[dict], bool]:
    """以固定字段查询标准名或 JSON 别名；字面量转义并对高重复命中保守处理。"""
    name = normalize_item_name(query_name)
    if method == "exact":
        expression = build_milvus_string_eq_filter("item_name", name)
    elif method == "alias":
        expression = f'json_contains(metadata["aliases"], {escape_milvus_string(name)})'
    else:
        raise ValueError("标量主体查询仅支持标准名或别名")
    with _sdk_operation("query_item_entities"):
        rows = client.query(collection_name=settings.milvus_collection, filter=expression,
                            output_fields=OUTPUT_FIELDS, limit=EXACT_LIMIT, timeout=settings.timeout,
                            consistency_level="Strong")
    if not isinstance(rows, list) or len(rows) > EXACT_LIMIT:
        raise ValueError("主体查询返回数量或格式无效")
    candidates = normalize_item_entities(rows, query_name, method)
    capped = len(rows) == EXACT_LIMIT
    logger.info("[query_item_entities] 方式=%s | 主体数=%d | 触及数量上限=%s", method, len(candidates), capped)
    return candidates[:TOP_K], capped


@log_step
def select_hybrid_entity(candidates: list[dict], raw_count: int, config: AlignmentConfig) -> tuple[list, list]:
    """同时检查绝对得分和领先差；重复文档占满 Top3 时不虚构第二名差距。"""
    if not candidates:
        return [], []
    lead = candidates[0]["score"] - (candidates[1]["score"] if len(candidates) > 1 else 0)
    censored = raw_count >= TOP_K and len(candidates) == 1
    confirmed = candidates[0]["score"] >= config.min_score and lead >= config.min_margin and not censored
    logger.info("[select_hybrid_entity] 候选数=%d | 自动确认=%s | 单主体占满召回=%s",
                len(candidates), confirmed, censored)
    return ([dict(candidates[0])], []) if confirmed else ([], [dict(item) for item in candidates[:TOP_K]])


def unique_model_name(name, original, catalog):
    """仅当原句出现同一完整型号且在已发布目录唯一时，才尝试标准名核验。"""
    import re
    from app.query_process.query_planning import _model_identifiers
    ids = _model_identifiers(name)
    if len(ids) != 1 or not ids.issubset(_model_identifiers(original)):
        return None
    token = next(iter(ids))
    if len(token) < 4 or sum(ch.isdigit() for ch in token) < 2:
        return None
    matches = [n for n in catalog if token in _model_identifiers(n)]
    if len(matches) != 1:
        return None
    # 自带品牌或系列前缀的查询必须和标准名称一致，避免吞掉冲突品牌。
    def compact(s):
        return re.sub(r"[\s_.-]", "", s).casefold()
    return matches[0] if compact(name) in compact(matches[0]) else None


@log_step
def align_item_names(names: list[str], *, original_query="") -> dict:
    """标准名→别名→批量编码后混合 Top3；失败显式抛错，零命中保留 unresolved。"""
    if not isinstance(names, list) or len(names) > 3:
        raise ValueError("主体对齐接收最多三个商品名")
    requested, seen = [], set()
    for name in names:
        if not isinstance(name, str) or not 0 < len(name) <= 128:
            raise ValueError("主体名称必须为 1 至 128 字符")
        normalized = normalize_item_name(name)
        if normalized not in seen:
            seen.add(normalized)
            requested.append(name)
    result = {"confirmed_entities": [], "entity_candidates": [], "unresolved_names": []}
    if not requested:
        logger.info("[align_item_names] 分支=空商品列表 | 无外部调用")
        return result
    settings, config = load_alignment_config()
    client = milvus_client.get_client(settings)
    metric = inspect_item_collection(client, settings)
    pending = []
    catalog = []
    if original_query:
        from kb.milvus_versions import VersionRegistry
        registry = VersionRegistry(settings)
        with registry.transaction() as db:
            catalog = [r[0] for r in db.execute("SELECT item FROM active WHERE scope=?", (registry.scope,))]
    for name in requested:
        for method in ("exact", "alias"):
            candidates, capped = query_item_entities(client, settings, name, method)
            if candidates:
                target = "confirmed_entities" if len(candidates) == 1 and not capped else "entity_candidates"
                result[target].extend(candidates)
                logger.info("[align_item_names] 分支=%s | 自动确认=%s | 主体数=%d",
                            method, target == "confirmed_entities", len(candidates))
                break
        else:
            canonical = unique_model_name(name,original_query,catalog) if catalog else None
            if canonical:
                hits, capped = query_item_entities(client,settings,canonical,"exact")
                if len(hits)==1 and not capped:
                    result["confirmed_entities"].append(dict(hits[0],query_name=name))
                    logger.info("[align_item_names] 分支=明确型号唯一且标准名已复核")
                    continue
            pending.append(name)
    if pending:
        logger.info("[align_item_names] 阶段=双向量编码 | 商品数=%d", len(pending))
        with search_stage("主体名称双向量编码", node_name="align_item_names"):
            vectors = encode_bge_texts([normalize_item_name(name) for name in pending], settings)
        if (not isinstance(vectors, dict) or not isinstance(vectors.get("dense"), list)
                or not isinstance(vectors.get("sparse"), list)
                or len(vectors["dense"]) != len(pending) or len(vectors["sparse"]) != len(pending)):
            raise ValueError("主体编码返回数量不一致")
        for index, name in enumerate(pending):
            dense, sparse = vectors["dense"][index], vectors["sparse"][index]
            if not isinstance(dense, list) or len(dense) != settings.embedding_dimension:
                raise ValueError("主体向量维度不一致")
            requests = build_hybrid_search_requests(dense, sparse,
                dense_params={"metric_type": metric}, sparse_params={"metric_type": "IP"}, limit=TOP_K)
            hits = hybrid_search(client, settings.milvus_collection, requests, ranker_weights=RANKER_WEIGHTS,
                norm_score=True, limit=TOP_K, output_fields=OUTPUT_FIELDS, timeout=settings.timeout,
                version_settings=settings)
            if hits is None:
                raise ValueError("主体混合检索失败，未产生可确认结果")
            if (not isinstance(hits, list) or len(hits) != 1 or not isinstance(hits[0], list)
                    or len(hits[0]) > TOP_K):
                raise ValueError("主体混合检索响应格式无效")
            candidates = normalize_item_entities(hits[0], name, "hybrid")
            confirmed, uncertain = select_hybrid_entity(candidates, len(hits[0]), config)
            result["confirmed_entities"].extend(confirmed)
            result["entity_candidates"].extend(uncertain)
            if not candidates:
                result["unresolved_names"].append(name)
    logger.info("[align_item_names] 对齐完成 | 输入数=%d | 确认数=%d | 候选数=%d | 未命中数=%d",
                len(requested), len(result["confirmed_entities"]), len(result["entity_candidates"]),
                len(result["unresolved_names"]))
    return result


__all__ = ["align_item_names", "AlignmentConfig"]
