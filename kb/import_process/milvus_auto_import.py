"""版本入库服务：全量预检、AutoID 集合、候选版本回读与回执绑定。"""
from copy import deepcopy
from collections.abc import Sequence
import hashlib
import json
from pathlib import Path

from pymilvus import DataType, MilvusClient

from kb.import_process.chunk_storage import build_chunk_record, chunk_collection_schema, TEXT_FIELDS
from kb.import_process.item_services import ItemRecognitionConfig
from kb.milvus_client import _sdk_operation
from kb.milvus_filters import build_milvus_string_eq_filter
from state import WorkflowState, DocumentChunk, validate_task_id
from workflow_logging import logger, log_step


@log_step
def prepare_import_chunks(state: WorkflowState, settings: ItemRecognitionConfig) -> dict:
    """所有输入和向量在联网前完成校验；提取维度并生成不含自增主键的记录。"""
    if not isinstance(state, dict) or not isinstance(state.get("chunks"), list) or not state["chunks"]:
        raise ValueError("入库需要非空 chunks 列表")
    task_id = validate_task_id(state.get("task_id"))
    if state.get("chunk_embedding_status", "complete") != "complete" or state.get("chunk_embedding_failed_ids"):
        raise ValueError("所有切片向量必须完整生成后才能替换旧数据")
    chunks = deepcopy(state["chunks"])
    if any(not isinstance(c, dict) for c in chunks):
        raise ValueError("切片必须是字典")
    item_name = state.get("item_name", chunks[0].get("item_name"))
    if not isinstance(item_name, str) or not item_name.strip():
        raise ValueError("缺少有效 item_name")
    source = state.get("source_path")
    document_id = state.get("item_document_id") or hashlib.sha256(
        (str(Path(source).resolve()) if source else "task:" + task_id).encode()).hexdigest()
    item_id = state.get("item_id") or hashlib.sha256(item_name.casefold().encode()).hexdigest()
    context = {**state, "task_id": task_id, "item_name": item_name, "item_id": item_id,
               "item_document_id": document_id,
               "file_title": state.get("file_title", chunks[0].get("file_title", item_name))}
    records, source_ids, dimension = [], set(), None
    for chunk in chunks:
        source_id = chunk.get("source_chunk_id", chunk.get("chunk_id"))
        if not isinstance(source_id, str) or not source_id.strip() or source_id in source_ids:
            raise ValueError("源切片编号必须为非空且唯一的字符串；自增编号不能替代 source_chunk_id")
        if isinstance(chunk.get("chunk_id"), str) and chunk["chunk_id"] != source_id:
            raise ValueError("chunk_id 与 source_chunk_id 不一致")
        source_ids.add(source_id)
        # 兼容旧备份的整数 chunk_id，但只接受其明确保存的 source_chunk_id。
        # 重导入时不沿用旧数据库 pk，源编号则一直保留。
        chunk.pop("pk", None)
        chunk["chunk_id"] = source_id
        for key in ("item_name", "item_id", "item_document_id", "task_id"):
            if key in chunk and chunk[key] != context[key]:
                raise ValueError("切片与全局关联字段不一致")
            chunk[key] = context[key]
        chunk.setdefault("file_title", context["file_title"])
        dense = chunk.get("dense_vector")
        if not isinstance(dense, (list, tuple)) or not dense:
            raise ValueError("切片缺少非空 dense_vector")
        dimension = len(dense) if dimension is None else dimension
        if len(dense) != dimension or dimension != settings.embedding_dimension:
            raise ValueError("切片向量维度不一致或与配置不匹配")
        # 复用既有容量、1024维Dense与Sparse校验；仅在副本上临时使用源编号。
        chunk["source_chunk_id"] = source_id
        record = build_chunk_record({**chunk, "chunk_id": source_id}, context)
        record.pop("id")
        record.pop("chunk_id")
        record["source_chunk_id"] = source_id
        # 前四列由 Schema 控制；记录也用相同业务字段顺序构建。
        record = {key: record[key] for key in ("file_title", "item_name", "content")} | {
            key: value for key, value in record.items() if key not in {"file_title", "item_name", "content"}}
        records.append(record)
    if settings.embedding_backend != "bge_m3" or dimension != 1024:
        raise ValueError("当前双路入库仅支持 BGE-M3 的 1024 维向量")
    # 验证最终数据可序列化，在任何写入前拒绝非法类型。
    json.dumps(records, ensure_ascii=False, allow_nan=False)
    logger.info("[prepare_import_chunks] 全量预检通过 | 切片=%d | Dense维度=%d", len(chunks), dimension)
    return {"chunks": chunks, "records": records, "dimension": dimension, "item_name": item_name}


@log_step
def auto_chunk_schema(settings: ItemRecognitionConfig, dimension: int):
    """固定 pk/file_title/item_name/content 的业务列顺序，保留辅助字段与双向量。"""
    if dimension != settings.embedding_dimension or dimension != 1024:
        raise ValueError("AutoID 集合维度必须匹配 BGE-M3")
    base, indexes = chunk_collection_schema(settings)
    schema = MilvusClient.create_schema(auto_id=True, enable_dynamic_field=False,
                                       description="zhanggui-auto-chunk-v3:" + base.description)
    schema.add_field("pk", DataType.INT64, is_primary=True, auto_id=True)
    for name in ("file_title", "item_name", "content"):
        schema.add_field(name, DataType.VARCHAR, max_length=TEXT_FIELDS[name])
    for name, length in TEXT_FIELDS.items():
        if name not in {"id", "chunk_id", "file_title", "item_name", "content"}:
            schema.add_field(name, DataType.VARCHAR, max_length=length)
    schema.add_field("source_chunk_id", DataType.VARCHAR, max_length=512)
    schema.add_field("metadata", DataType.JSON)
    schema.add_field("dense", DataType.FLOAT_VECTOR, dim=dimension)
    schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
    logger.info("[auto_chunk_schema] 业务列=pk,file_title,item_name,content | Dense维度=%d", dimension)
    return schema, indexes


@log_step
def ensure_auto_chunk_collection(client, settings: ItemRecognitionConfig, dimension: int) -> None:
    """仅创建缺失集合；旧手动主键或不兼容结构直接拒绝，不自动删库改表。"""
    schema, indexes = auto_chunk_schema(settings, dimension)
    name, timeout = settings.milvus_chunk_collection, settings.timeout
    with _sdk_operation("auto_chunk_collection"):
        if not client.has_collection(name, timeout=timeout):
            logger.info("[ensure_auto_chunk_collection] 创建自增主键集合与双路索引")
            client.create_collection(name, schema=schema, index_params=indexes,
                                     consistency_level="Strong", timeout=timeout)
        actual = client.describe_collection(name, timeout=timeout)
        expected = schema.to_dict()
        if (actual.get("description") != expected["description"] or actual.get("auto_id") is not True
                or actual.get("enable_dynamic_field") is not False):
            raise ValueError("集合不是兼容的 AutoID 切片集合")
        fields = {f["name"]: f for f in actual.get("fields", [])}
        if list(fields) != [f["name"] for f in expected["fields"]]:
            raise ValueError("AutoID 集合字段或顺序不匹配，请使用新 v3 集合，旧集合不会自动覆盖")
        for field in expected["fields"]:
            current = fields[field["name"]]
            if (current.get("type") != field["type"]
                    or bool(current.get("is_primary")) != bool(field.get("is_primary"))
                    or current.get("nullable", False)):
                raise ValueError("AutoID 集合字段类型不匹配")
            for key, value in field.get("params", {}).items():
                if str(current.get("params", {}).get(key)) != str(value):
                    raise ValueError("AutoID 集合维度或容量不匹配")
        specs = {}
        for index_name in client.list_indexes(name, timeout=timeout):
            spec = client.describe_index(name, index_name, timeout=timeout)
            specs[spec.get("field_name")] = spec
        for field, kind in (("dense", "AUTOINDEX"), ("sparse", "SPARSE_INVERTED_INDEX")):
            if specs.get(field, {}).get("metric_type") != "IP" or specs[field].get("index_type") != kind:
                raise ValueError("AutoID 集合索引不匹配")
        client.load_collection(name, timeout=timeout)
    logger.info("[ensure_auto_chunk_collection] Schema、维度与索引校验完成")


@log_step
def read_item_chunk_keys(client, item_name: str, settings: ItemRecognitionConfig, *, version: str | None = None) -> dict:
    """按商品精确匹配，强一致分页读取自增ID、源编号和任务编号用于校验。"""
    if not isinstance(item_name, str) or not item_name.strip():
        raise ValueError("商品名不得为空")
    expr = build_milvus_string_eq_filter("item_name", item_name)
    if version is not None:
        from kb.milvus_versions import version_filter
        expr = version_filter(item_name, version)
    rows = {}
    with _sdk_operation("read_item_chunk_keys"):
        iterator = client.query_iterator(settings.milvus_chunk_collection, filter=expr, batch_size=512,
                                         output_fields=["pk", "source_chunk_id", "task_id"],
                                         consistency_level="Strong", timeout=settings.timeout)
        try:
            while True:
                batch = iterator.next()
                if not batch:
                    break
                for row in batch:
                    key = row["pk"]
                    if type(key) is not int or not 0 <= key < 2**63 or key in rows:
                        raise ValueError("Milvus 自增主键返回无效")
                    rows[key] = (row["source_chunk_id"], row["task_id"])
                logger.info("[read_item_chunk_keys] 读取进度 | 数量=%d", len(rows))
        finally:
            iterator.close()
    return rows


@log_step
def insert_auto_chunks(client, prepared: dict, settings: ItemRecognitionConfig) -> list[DocumentChunk]:
    """串行批插入并核对数量、ID与源片对应关系；任一批失败立即停止。"""
    chunks, records = deepcopy(prepared["chunks"]), prepared["records"]
    version = prepared.get("import_version")
    if not version or any(record.get("metadata", {}).get("import_version") != version for record in records):
        raise ValueError("批量入库必须绑定同一候选版本")
    from kb.milvus_versions import version_filter
    version_filter(prepared["item_name"], version)  # 写入前检查版本格式与过滤安全性。
    seen = set()
    size = settings.milvus_chunk_batch_size
    for start in range(0, len(records), size):
        batch = records[start:start + size]
        logger.info("[insert_auto_chunks] 批次开始 | 批次=%d | 数量=%d", start//size+1, len(batch))
        with _sdk_operation("insert_auto_chunks"):
            receipt = client.insert(settings.milvus_chunk_collection, data=batch, timeout=settings.timeout)
            ids = receipt.get("ids")
            if (receipt.get("insert_count") != len(batch) or not isinstance(ids, Sequence) or isinstance(ids, (str, bytes)) or len(ids) != len(batch)
                    or any(type(key) is not int or not 0 <= key < 2**63 for key in ids)
                    or len(set(ids)) != len(ids) or seen.intersection(ids)):
                raise ValueError("批次插入回执数量或自增 ID 无效")
            ids = list(ids)  # SDK INT64 回执可能是 protobuf RepeatedScalarContainer。
            seen.update(ids)
            for offset, key in enumerate(ids):
                chunks[start + offset]["pk"] = key
        logger.info("[insert_auto_chunks] 批次完成 | 已确认=%d/%d", len(seen), len(records))
    actual = read_item_chunk_keys(client, prepared["item_name"], settings, version=prepared["import_version"])
    expected = {c["pk"]: (c["source_chunk_id"], c["task_id"]) for c in chunks}
    if actual != expected:
        raise ValueError("入库回读与自增 ID 绑定不一致")
    logger.info("[insert_auto_chunks] 全部ID绑定与回读通过 | 切片=%d", len(chunks))
    return chunks
