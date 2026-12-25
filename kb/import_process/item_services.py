"""主体节点外部接口：兼容模型 API 与 Milvus REST v2，不保存凭据。"""

from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Mapping
from urllib.parse import urlsplit

import requests

from workflow_logging import logger, log_step


@dataclass(frozen=True)
class ItemRecognitionConfig:
    llm_base: str = ""
    llm_key: str = field(default="", repr=False)
    llm_model: str = "qwen-flash"
    temperature: float = 0.1
    first_k: int = 3
    context_chars: int = 6000
    timeout: float = 60
    attempts: int = 3
    embedding_backend: str = "api"
    bge_model_path: str = ""
    bge_device: str = "cpu"
    bge_fp16: bool = False
    bge_batch_size: int = 1
    bge_max_length: int = 512
    bge_chunk_max_length: int = 2048
    embedding_base: str = ""
    embedding_key: str = field(default="", repr=False)
    embedding_model: str = ""
    embedding_dimension: int = 0
    milvus_uri: str = ""
    milvus_token: str = field(default="", repr=False)
    milvus_database: str = "default"
    milvus_collection: str = "zhanggui_items_v1"
    milvus_chunk_collection: str = "zhanggui_chunks_bge_m3_auto_v3"
    milvus_chunk_batch_size: int = 32
    milvus_version_db: str = ".local/milvus_versions.sqlite3"
    milvus_version_retention_seconds: int = 3600

    def __post_init__(self) -> None:
        """允许服务暂缺，但拒绝格式错误、危险 URL 和无界重试参数。"""
        for name in ("llm_base", "embedding_base", "milvus_uri"):
            value = getattr(self, name)
            if value:
                parsed = urlsplit(value)
                if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                        or parsed.username or parsed.password or parsed.query or parsed.fragment):
                    raise ValueError(f"{name} 必须是无凭据、无查询参数的 HTTP/HTTPS 服务地址")
        for name, lower, upper in (("first_k", 1, 20), ("context_chars", 256, 32000),
                                    ("attempts", 1, 5), ("embedding_dimension", 0, 32768)):
            value = getattr(self, name)
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"{name} 必须为 {lower} 至 {upper} 的整数")
        if self.embedding_backend not in {"api", "bge_m3"}:
            raise ValueError("ITEM_EMBEDDING_BACKEND 必须为 api 或 bge_m3")
        if self.embedding_backend == "bge_m3" and self.embedding_dimension != 1024:
            raise ValueError("BGE-M3 的 Dense 维度必须为 1024")
        if not re.fullmatch(r"cpu|cuda(?::[0-9]+)?", self.bge_device):
            raise ValueError("BGE_M3_DEVICE 必须为 cpu、cuda 或 cuda:设备序号")
        if type(self.bge_fp16) is not bool or (self.bge_device == "cpu" and self.bge_fp16):
            raise ValueError("BGE_M3_USE_FP16 必须为布尔值，CPU 模式应为 false")
        if type(self.bge_batch_size) is not int or not 1 <= self.bge_batch_size <= 32:
            raise ValueError("BGE_M3_BATCH_SIZE 必须为 1 至 32 的整数")
        if type(self.bge_max_length) is not int or not 16 <= self.bge_max_length <= 8192:
            raise ValueError("BGE_M3_MAX_LENGTH 必须为 16 至 8192 的整数")
        if type(self.bge_chunk_max_length) is not int or not 16 <= self.bge_chunk_max_length <= 8192:
            raise ValueError("BGE_M3_CHUNK_MAX_LENGTH 必须为 16 至 8192 的整数")
        if not math.isfinite(self.timeout) or not 1 <= self.timeout <= 300:
            raise ValueError("主体节点超时必须为 1 至 300 秒")
        if not math.isfinite(self.temperature) or not 0 <= self.temperature < 2:
            raise ValueError("主体节点 temperature 必须在 [0, 2) 内")
        if type(self.milvus_chunk_batch_size) is not int or not 1 <= self.milvus_chunk_batch_size <= 128:
            raise ValueError("MILVUS_CHUNK_BATCH_SIZE 必须为 1 至 128 的整数")
        if self.milvus_chunk_collection == self.milvus_collection:
            raise ValueError("切片与主体不能使用同一 Milvus 集合")
        if not isinstance(self.milvus_version_db, str) or not self.milvus_version_db.strip():
            raise ValueError("MILVUS_VERSION_DB 必须是非空本地文件路径")
        if (type(self.milvus_version_retention_seconds) is not int
                or not 3600 <= self.milvus_version_retention_seconds <= 31536000):
            raise ValueError("MILVUS_VERSION_RETENTION_SECONDS 必须为 3600 至 31536000 的整数")
        for name in ("milvus_database", "milvus_collection", "milvus_chunk_collection"):
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,254}", getattr(self, name)):
                raise ValueError(f"{name} 只能使用字母、数字和下划线，不能以数字开头")


def load_item_config(environ: Mapping[str, str] | None = None) -> ItemRecognitionConfig:
    """复用共享文本模型配置；Embedding 必须显式配置，避免误用模型或密钥。"""
    env = {key: value.strip() for key, value in (os.environ if environ is None else environ).items()}
    backend = env.get("ITEM_EMBEDDING_BACKEND") or "api"
    fp16 = (env.get("BGE_M3_USE_FP16") or "false").lower()
    if fp16 not in {"true", "false"}:
        raise ValueError("BGE_M3_USE_FP16 必须为 true 或 false")
    model_path = env.get("BGE_M3_MODEL_PATH", "")
    if model_path:
        resolved = Path(model_path).expanduser()
        if not resolved.is_absolute():
            resolved = Path(__file__).resolve().parents[2] / resolved
        model_path = str(resolved.resolve())
    return ItemRecognitionConfig(
        llm_base=env.get("ITEM_LLM_BASE_URL") or env.get("OPENAI_API_BASE", ""),
        llm_key=env.get("ITEM_LLM_API_KEY") or env.get("OPENAI_API_KEY", ""),
        llm_model=env.get("ITEM_LLM_MODEL") or env.get("LLM_DEFAULT_MODEL") or "qwen-flash",
        temperature=float(env.get("LLM_DEFAULT_TEMPERATURE") or "0.1"),
        first_k=int(env.get("ITEM_CONTEXT_CHUNKS") or "3"),
        context_chars=int(env.get("ITEM_CONTEXT_CHARS") or "6000"),
        timeout=float(env.get("ITEM_TIMEOUT") or "60"), attempts=int(env.get("ITEM_MAX_ATTEMPTS") or "3"),
        embedding_backend=backend, bge_model_path=model_path,
        bge_device=env.get("BGE_M3_DEVICE") or "cpu", bge_fp16=fp16 == "true",
        bge_batch_size=int(env.get("BGE_M3_BATCH_SIZE") or "1"),
        bge_max_length=int(env.get("BGE_M3_MAX_LENGTH") or "512"),
        bge_chunk_max_length=int(env.get("BGE_M3_CHUNK_MAX_LENGTH") or "2048"),
        embedding_base=env.get("EMBEDDING_API_BASE", ""), embedding_key=env.get("EMBEDDING_API_KEY", ""),
        embedding_model=env.get("EMBEDDING_MODEL") or ("BAAI/bge-m3" if backend == "bge_m3" else ""),
        embedding_dimension=int(env.get("EMBEDDING_DIMENSION") or ("1024" if backend == "bge_m3" else "0")),
        milvus_uri=env.get("MILVUS_URI", ""), milvus_token=env.get("MILVUS_TOKEN", ""),
        milvus_database=env.get("MILVUS_DATABASE") or "default",
        milvus_collection=env.get("MILVUS_COLLECTION") or "zhanggui_items_v1",
        milvus_chunk_collection=env.get("MILVUS_CHUNK_COLLECTION") or "zhanggui_chunks_bge_m3_auto_v3",
        milvus_chunk_batch_size=int(env.get("MILVUS_CHUNK_BATCH_SIZE") or "32"),
        milvus_version_db=env.get("MILVUS_VERSION_DB") or ".local/milvus_versions.sqlite3",
        milvus_version_retention_seconds=int(env.get("MILVUS_VERSION_RETENTION_SECONDS") or "3600"),
    )


def missing_item_settings(settings: ItemRecognitionConfig) -> list[str]:
    """汇总缺少的必填配置名；Milvus 无鉴权实例允许 token 为空。"""
    names = {
        "llm_base": "OPENAI_API_BASE / ITEM_LLM_BASE_URL",
        "llm_key": "OPENAI_API_KEY / ITEM_LLM_API_KEY", "llm_model": "LLM_DEFAULT_MODEL",
        "embedding_base": "EMBEDDING_API_BASE", "embedding_key": "EMBEDDING_API_KEY",
        "embedding_model": "EMBEDDING_MODEL", "embedding_dimension": "EMBEDDING_DIMENSION",
        "milvus_uri": "MILVUS_URI",
    }
    if settings.embedding_backend == "bge_m3":
        for attr in ("embedding_base", "embedding_key", "embedding_model", "embedding_dimension"):
            names.pop(attr)
        names["bge_model_path"] = "BGE_M3_MODEL_PATH"
    missing = [name for attr, name in names.items() if not getattr(settings, attr)]
    if settings.embedding_backend == "bge_m3" and settings.bge_model_path and not Path(settings.bge_model_path).is_dir():
        missing.append("BGE_M3_MODEL_PATH（目录不存在）")
    return missing


def post_service_json(session: requests.Session, url: str, token: str, payload: dict,
                      settings: ItemRecognitionConfig, label: str) -> dict:
    """有界重试网络错误、429/5xx，禁止重定向，不输出请求或响应内容。"""
    for attempt in range(settings.attempts):
        retry_delay = 2 ** attempt
        try:
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            with session.post(url, headers=headers, json=payload, timeout=(10, settings.timeout),
                              allow_redirects=False) as response:
                status = response.status_code
                if 200 <= status < 300:
                    try:
                        data = response.json()
                    except ValueError:
                        raise RuntimeError(f"{label} 返回无效 JSON") from None
                    if not isinstance(data, dict):
                        raise RuntimeError(f"{label} 响应必须为 JSON 对象")
                    return data
                if status != 429 and not 500 <= status <= 599:
                    raise RuntimeError(f"{label} 请求失败：HTTP {status}")
                raw_delay = response.headers.get("Retry-After", "0")
                try:
                    delay = float(raw_delay)
                except (ValueError, TypeError):
                    raise RuntimeError(f"{label} 指定了日期格式重试时间，请稍后再试") from None
                if not math.isfinite(delay) or delay > 60:
                    raise RuntimeError(f"{label} 要求较长等待，请稍后再试")
                retry_delay = max(retry_delay, delay)
        except requests.RequestException:
            status = "network_error"
        if attempt + 1 >= settings.attempts:
            raise RuntimeError(f"{label} 请求重试耗尽")
        logger.warning("[%s] 重试 | 状态=%s | 尝试=%d/%d | 等待=%.1fs",
                       label, status, attempt + 1, settings.attempts, retry_delay)
        time.sleep(retry_delay)
    raise RuntimeError(f"{label} 未返回结果")


@log_step
def embed_item_name(text: str, settings: ItemRecognitionConfig, session: requests.Session) -> list[float]:
    """生成实体 Dense 向量，严格核对索引、维度、数值和非零向量。"""
    data = post_service_json(session, settings.embedding_base.rstrip("/") + "/embeddings",
                             settings.embedding_key,
                             {"model": settings.embedding_model, "input": [text], "encoding_format": "float"},
                             settings, "embed_item_name")
    items = data.get("data")
    if (not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict)
            or items[0].get("index") != 0):
        raise RuntimeError("Embedding 返回数量或索引无效")
    vector = items[0].get("embedding")
    if (not isinstance(vector, list) or len(vector) != settings.embedding_dimension
            or any(type(value) not in {int, float} or not math.isfinite(value) or abs(value) > 3.4e38 for value in vector)
            or not any(vector)):
        raise RuntimeError("Embedding 向量维度或数值无效")
    logger.info("[embed_item_name] Dense 向量生成完成 | 维度=%d", len(vector))
    return [float(value) for value in vector]


def milvus_request(session: requests.Session, settings: ItemRecognitionConfig, operation: str, **payload) -> dict:
    """发送固定 Milvus REST v2 操作并检查业务码，业务错误不会伪装成成功。"""
    allowed = {"collections/has", "collections/create", "collections/describe", "entities/upsert"}
    if operation not in allowed:
        raise ValueError("未允许的 Milvus 操作")
    response = post_service_json(session, settings.milvus_uri.rstrip("/") + "/v2/vectordb/" + operation,
                                 settings.milvus_token,
                                 {"dbName": settings.milvus_database, "collectionName": settings.milvus_collection, **payload},
                                 settings, "milvus_request")
    if type(response.get("code")) is not int or response["code"] != 0:
        raise RuntimeError("Milvus 返回业务错误；请核对版本、权限与集合配置")
    data = response.get("data", {})
    if not isinstance(data, dict):
        raise RuntimeError("Milvus 返回无效数据结构")
    return data


def item_collection_schema(settings: ItemRecognitionConfig) -> dict:
    """按后端构建 Dense/Sparse 索引及模型指纹，禁用动态字段。"""
    fingerprint = hashlib.sha256(json.dumps(["item-v2", settings.embedding_backend, settings.embedding_base.rstrip("/"),
                                              settings.embedding_model, settings.embedding_dimension,
                                              "name-and-aliases", "chinese",
                                              settings.bge_max_length if settings.embedding_backend == "bge_m3" else None,
                                              *(["dense-l2-ip_sparse-native-ip"] if settings.embedding_backend == "bge_m3" else [])],
                                             ensure_ascii=False).encode()).hexdigest()
    fields = []
    for name, length in (("id", 64), ("item_id", 64), ("item_name", 512),
                         ("file_title", 2048), ("source_path", 4096), ("search_text", 8192)):
        entry = {"fieldName": name, "dataType": "VarChar", "elementTypeParams": {"max_length": str(length)}}
        if name == "id":
            entry["isPrimary"] = True
        if name == "search_text" and settings.embedding_backend == "api":
            entry["elementTypeParams"].update(enable_analyzer=True, analyzer_params={"type": "chinese"})
        fields.append(entry)
    fields.extend([
        {"fieldName": "metadata", "dataType": "JSON"},
        {"fieldName": "dense", "dataType": "FloatVector", "elementTypeParams": {"dim": str(settings.embedding_dimension)}},
        {"fieldName": "sparse", "dataType": "SparseFloatVector"},
    ])
    return {"description": "zhanggui-item-v2:" + fingerprint,
            "schema": {"autoID": False, "enableDynamicField": False, "fields": fields,
                       "functions": [{"name": "item_bm25", "type": "BM25", "inputFieldNames": ["search_text"],
                                      "outputFieldNames": ["sparse"], "params": {}}] if settings.embedding_backend == "api" else []},
            "indexParams": [
                {"fieldName": "dense", "indexName": "item_dense", "metricType": "IP" if settings.embedding_backend == "bge_m3" else "COSINE", "params": {"index_type": "AUTOINDEX"}},
                {"fieldName": "sparse", "indexName": "item_sparse", "metricType": "BM25" if settings.embedding_backend == "api" else "IP",
                 "params": {"index_type": "SPARSE_INVERTED_INDEX", "inverted_index_algo": "DAAT_MAXSCORE"}},
            ]}


@log_step
def ensure_item_collection(settings: ItemRecognitionConfig, session: requests.Session) -> None:
    """仅创建不存在的集合；已有集合的模型、字段、维度和索引必须兼容。"""
    spec = item_collection_schema(settings)
    existence = milvus_request(session, settings, "collections/has")
    if type(existence.get("has")) is not bool:
        raise RuntimeError("Milvus 集合存在性响应无效")
    if not existence["has"]:
        try:
            milvus_request(session, settings, "collections/create", **spec)
        except RuntimeError:
            # 并发创建或网络响应丢失时，以后续存在性和 schema 校验为准。
            if milvus_request(session, settings, "collections/has").get("has") is not True:
                raise
    actual = milvus_request(session, settings, "collections/describe")
    if (actual.get("description") != spec["description"]
            or actual.get("autoId", actual.get("autoID")) is not False
            or actual.get("enableDynamicField") is not False):
        raise RuntimeError("Milvus 已有集合归属或模型配置不匹配，不会覆盖")
    fields = {entry.get("name"): entry for entry in actual.get("fields", [])}
    for expected in spec["schema"]["fields"]:
        field_data = fields.get(expected["fieldName"], {})
        if field_data.get("type") != expected["dataType"]:
            raise RuntimeError("Milvus 集合字段类型不兼容")
        params = {item["key"]: str(item["value"]) for item in field_data.get("params", [])}
        for key in ("dim", "max_length"):
            if key in expected.get("elementTypeParams", {}) and params.get(key) != expected["elementTypeParams"][key]:
                raise RuntimeError("Milvus 集合向量维度或文本容量不兼容")
    if fields["id"].get("primaryKey") is not True:
        raise RuntimeError("Milvus 集合主键不兼容")
    indexes = {entry.get("fieldName"): entry.get("metricType") for entry in actual.get("indexes", [])}
    expected_indexes = {entry["fieldName"]: entry["metricType"] for entry in spec["indexParams"]}
    if any(indexes.get(name) != metric for name, metric in expected_indexes.items()):
        raise RuntimeError("Milvus Dense/Sparse 索引不匹配，不会自动重建已有索引")
    logger.info("[ensure_item_collection] 集合结构与模型指纹检查通过")


@log_step
def upsert_item_record(record: dict, settings: ItemRecognitionConfig, session: requests.Session) -> None:
    """按文档稳定主键幂等写入；Sparse 由服务端 BM25 生成，不发送空向量。"""
    ensure_item_collection(settings, session)
    for name, limit in (("item_name", 512), ("file_title", 2048), ("source_path", 4096), ("search_text", 8192)):
        if len(record[name].encode("utf-8")) > limit:
            raise ValueError(f"Milvus {name} 超过 UTF-8 字节容量")
    if len(json.dumps(record["metadata"], ensure_ascii=False).encode("utf-8")) > 60000:
        raise ValueError("实体关联元数据超过容量，请拆分文档")
    result = milvus_request(session, settings, "entities/upsert", data=[record])
    if result.get("upsertCount") != 1 or result.get("upsertIds") != [record["id"]]:
        raise RuntimeError("Milvus 写入回执不完整，状态未知；可用相同文档主键重试")
    logger.info("[upsert_item_record] 写入回执确认 | 记录=1 | 后端=%s", settings.embedding_backend)
