"""商品名增强切片逐条入库：独立集合、稳定主键、逐批确认和失败保留。"""

from copy import deepcopy
import hashlib
import json

from pymilvus import DataType, MilvusClient

from kb.import_process.item_services import ItemRecognitionConfig
from kb.milvus_client import milvus_client, _sdk_operation
from state import validate_task_id
from workflow_logging import logger, log_step


TEXT_FIELDS = {"id": 64, "chunk_id": 512, "document_id": 64, "item_id": 64,
               "item_name": 512, "file_title": 2048, "parent_title": 4096,
               "source_path": 4096, "task_id": 512, "content": 65535}


def chunk_collection_schema(settings: ItemRecognitionConfig):
    """生成独立 BGE 切片 schema 与 IP/IP 索引，指纹隔离文本配方和模型配置。"""
    if settings.embedding_backend != "bge_m3" or settings.embedding_dimension != 1024:
        raise ValueError("切片集合仅支持 BGE-M3 1024 维双向量")
    fingerprint = hashlib.sha256(json.dumps(
        ["chunk-v1", settings.embedding_model, 1024, "item_name+newline+content",
         settings.bge_chunk_max_length, "dense-l2-ip_sparse-native-ip"],
        ensure_ascii=False).encode()).hexdigest()
    schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False,
                                       description="zhanggui-chunk-v1:" + fingerprint)
    for name, length in TEXT_FIELDS.items():
        schema.add_field(name, DataType.VARCHAR, max_length=length, is_primary=name == "id")
    schema.add_field("metadata", DataType.JSON)
    schema.add_field("dense", DataType.FLOAT_VECTOR, dim=1024)
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
    indexes = MilvusClient.prepare_index_params()
    indexes.add_index(field_name="dense", index_name="chunk_dense", index_type="AUTOINDEX", metric_type="IP")
    indexes.add_index(field_name="sparse", index_name="chunk_sparse", index_type="SPARSE_INVERTED_INDEX",
                      metric_type="IP", params={"inverted_index_algo": "DAAT_MAXSCORE"})
    return schema, indexes


@log_step
def ensure_chunk_collection(client, settings: ItemRecognitionConfig) -> None:
    """创建缺失集合，严格核对已有字段/模型/索引；不删除或重建现有集合。"""
    schema, indexes = chunk_collection_schema(settings)
    name, timeout = settings.milvus_chunk_collection, settings.timeout
    with _sdk_operation("chunk_collection"):
        if not client.has_collection(name, timeout=timeout):
            logger.info("[ensure_chunk_collection] 创建切片集合")
            try:
                client.create_collection(name, schema=schema, index_params=indexes,
                                         consistency_level="Strong", timeout=timeout)
            except Exception:
                # 创建回执丢失或并发创建，以实际结构核验为准。
                if not client.has_collection(name, timeout=timeout):
                    raise
        actual = client.describe_collection(name, timeout=timeout)
        expected = schema.to_dict()
        if (actual.get("description") != expected["description"] or actual.get("auto_id") is not False
                or actual.get("enable_dynamic_field") is not False):
            raise ValueError("已有切片集合归属或模型配置不匹配")
        fields = {f["name"]: f for f in actual.get("fields", [])}
        if set(fields) != {f["name"] for f in expected["fields"]}:
            raise ValueError("已有切片集合字段不匹配")
        for field in expected["fields"]:
            current = fields[field["name"]]
            if (current.get("type") != field["type"]
                    or bool(current.get("is_primary")) != bool(field.get("is_primary"))
                    or current.get("nullable", False) or current.get("auto_id", False)):
                raise ValueError("已有切片字段类型或主键不匹配")
            for key, value in field.get("params", {}).items():
                if str(current.get("params", {}).get(key)) != str(value):
                    raise ValueError("已有切片字段容量或维度不匹配")
        index_fields = {}
        for index_name in client.list_indexes(name, timeout=timeout):
            spec = client.describe_index(name, index_name, timeout=timeout)
            index_fields[spec.get("field_name")] = spec
        for field, kind in (("dense", "AUTOINDEX"), ("sparse", "SPARSE_INVERTED_INDEX")):
            spec = index_fields.get(field, {})
            if spec.get("metric_type") != "IP" or spec.get("index_type") != kind:
                raise ValueError("已有切片索引不匹配")
        client.load_collection(name, timeout=timeout)
    logger.info("[ensure_chunk_collection] 切片集合检查完成并加载")


@log_step
def build_chunk_record(chunk: dict, state: dict) -> dict:
    """复制一片数据并验证容量/关联/双向量，JSON 稀疏字符串键恢复为整数。"""
    from kb.import_process.bge_embeddings import serialize_bge_vectors

    document_id = state["item_document_id"]
    chunk_id = chunk["chunk_id"]
    if not isinstance(chunk_id, str) or not chunk_id.strip():
        raise ValueError("chunk_id 必须非空")
    for key in ("item_document_id", "item_id", "item_name", "task_id"):
        if not isinstance(state.get(key), str) or not state[key].strip() or chunk.get(key) != state[key]:
            raise ValueError("切片与文档关联信息不匹配")
    validate_task_id(state["task_id"])
    record_id = hashlib.sha256(json.dumps([document_id, chunk_id], ensure_ascii=False).encode()).hexdigest()
    vectors = serialize_bge_vectors({"dense_vecs": [chunk["dense_vector"]],
                                     "lexical_weights": [chunk["sparse_vector"]]}, 1)
    record = {"id": record_id, "chunk_id": chunk_id, "document_id": document_id,
              "item_id": state["item_id"], "item_name": state["item_name"], "task_id": state["task_id"],
              "file_title": chunk.get("file_title", state["file_title"]),
              "parent_title": chunk.get("parent_title", ""), "source_path": str(state.get("source_path") or ""),
              "content": chunk["content"], "dense": vectors["dense"][0], "sparse": vectors["sparse"][0],
              "metadata": deepcopy({k: v for k, v in chunk.items()
                                    if k not in {*TEXT_FIELDS, "dense_vector", "sparse_vector"}})}
    for name, limit in TEXT_FIELDS.items():
        value = record[name]
        if not isinstance(value, str) or len(value.encode("utf-8")) > limit:
            raise ValueError("切片文本字段类型或 UTF-8 容量不合格")
    if not record["content"].strip():
        raise ValueError("切片正文为空")
    if len(json.dumps(record["metadata"], ensure_ascii=False, allow_nan=False).encode()) > 60000:
        raise ValueError("切片元数据超过容量")
    return record


@log_step
def store_document_chunks(state: dict, settings: ItemRecognitionConfig, *, client=None) -> dict:
    """返回入库局部状态，跳过本次向量失败片；单批回执未确认则失败并继续。"""
    chunks = state.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("逐片入库需要非空 chunks")
    ids = [chunk["chunk_id"] for chunk in chunks]
    if any(not isinstance(value, str) or not value.strip() for value in ids) or len(set(ids)) != len(ids):
        raise ValueError("切片编号必须有效且唯一")
    result = {"chunk_storage_status": "pending_config", "chunk_storage_collection": settings.milvus_chunk_collection,
              "chunk_storage_stats": {"total": len(chunks), "stored": 0, "failed": 0, "skipped": 0,
                                      "batches": 0, "failed_batches": 0},
              "chunk_storage_failed_ids": [], "chunk_storage_skipped_ids": [], "chunk_storage_record_ids": []}
    stats = result["chunk_storage_stats"]
    if not settings.milvus_uri or state.get("chunk_embedding_status") not in {"complete", "partial"}:
        result["chunk_storage_skipped_ids"] = list(ids)
        stats["skipped"] = len(ids)
        if settings.milvus_uri:
            result["chunk_storage_status"] = "skipped"
        logger.warning("[store_document_chunks] 跳过入库 | 原因=缺少地址或未完成向量生成 | 数量=%d", len(ids))
        return result
    failed_vectors = state.get("chunk_embedding_failed_ids", [])
    if (not isinstance(failed_vectors, list) or not set(failed_vectors).issubset(ids)
            or (state["chunk_embedding_status"] == "complete" and failed_vectors)
            or (state["chunk_embedding_status"] == "partial" and not failed_vectors)):
        raise ValueError("向量状态与失败切片列表不一致")
    records = []
    for chunk in chunks:
        if chunk["chunk_id"] in failed_vectors:
            result["chunk_storage_skipped_ids"].append(chunk["chunk_id"])
            continue
        try:
            records.append(build_chunk_record(chunk, state))
        except Exception:
            result["chunk_storage_failed_ids"].append(chunk["chunk_id"])
            logger.warning("[store_document_chunks] 单片校验失败，保留数据并继续")
    if records:
        try:
            client = client if client is not None else milvus_client.get_client(settings)
            ensure_chunk_collection(client, settings)
        except Exception:
            result["chunk_storage_failed_ids"].extend(row["chunk_id"] for row in records)
            logger.warning("[store_document_chunks] 连接或集合校验失败，未确认任何切片写入")
        else:
            size = settings.milvus_chunk_batch_size
            for start in range(0, len(records), size):
                batch = records[start:start + size]
                stats["batches"] += 1
                logger.info("[store_document_chunks] 批次开始 | 批次=%d | 本批=%d", stats["batches"], len(batch))
                try:
                    with _sdk_operation("chunk_upsert"):
                        receipt = client.upsert(settings.milvus_chunk_collection, data=batch, timeout=settings.timeout)
                        expected_ids = [row["id"] for row in batch]
                        if (receipt.get("upsert_count") != len(batch) or receipt.get("ids") != expected_ids):
                            raise RuntimeError("切片写入回执未完整确认")
                except Exception:
                    stats["failed_batches"] += 1
                    result["chunk_storage_failed_ids"].extend(row["chunk_id"] for row in batch)
                    logger.warning("[store_document_chunks] 本批未确认成功，可按原主键重试，继续后续批次")
                else:
                    result["chunk_storage_record_ids"].extend(expected_ids)
                logger.info("[store_document_chunks] 批次结束 | 已处理=%d/%d | 确认写入=%d",
                            start + len(batch), len(records), len(result["chunk_storage_record_ids"]))
    stats.update(stored=len(result["chunk_storage_record_ids"]), failed=len(result["chunk_storage_failed_ids"]),
                 skipped=len(result["chunk_storage_skipped_ids"]))
    result["chunk_storage_status"] = ("stored" if stats["stored"] == stats["total"] else
                                      "partial" if stats["stored"] else "failed" if stats["failed"] else "skipped")
    logger.info("[store_document_chunks] 入库结束 | 状态=%s | 写入=%d | 失败=%d | 跳过=%d",
                result["chunk_storage_status"], stats["stored"], stats["failed"], stats["skipped"])
    return result
