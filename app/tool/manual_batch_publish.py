"""本次设备手册批导入发布器：同主体多文件合并，复用原版本表及 CAS。"""
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import re
import tempfile

from pymilvus import AnnSearchRequest, WeightedRanker

from kb.import_process.chunk_storage import TEXT_FIELDS
from kb.import_process.milvus_auto_import import (
    ensure_auto_chunk_collection, insert_auto_chunks, prepare_import_chunks,
)
from kb.milvus_client import _sdk_operation, milvus_client
from kb.milvus_versions import VersionRegistry, version_filter
from workflow_logging import logger, log_step


_FIELDS = ["pk", *[k for k in TEXT_FIELDS if k not in {"id", "chunk_id"}],
           "source_chunk_id", "metadata", "dense", "sparse"]


def _read_records(client, settings, expr):
    """强一致分页读取完整记录；调用方负责持有版本读锁。"""
    rows, seen = [], set()
    with _sdk_operation("manual_batch_read_records"):
        iterator = client.query_iterator(
            settings.milvus_chunk_collection, filter=expr, batch_size=256,
            output_fields=_FIELDS, consistency_level="Strong", timeout=settings.timeout)
        try:
            while batch := iterator.next():
                for row in batch:
                    if not isinstance(row, dict) or any(k not in row for k in _FIELDS):
                        raise ValueError("完整切片回读缺少字段")
                    pk = row["pk"]
                    if type(pk) is not int or not 0 <= pk < 2**63 or pk in seen:
                        raise ValueError("完整切片回读主键无效")
                    seen.add(pk)
                    rows.append(deepcopy(row))
                logger.info("[manual_batch_read_records] 全量读取进度 | 切片=%d", len(rows))
        finally:
            iterator.close()
    return rows


def _read_base(client, registry, version, item):
    """在版本共享读事务中核对 CAS 基线并读取当前主体全部生效数据。"""
    with registry.transaction() as db:
        candidate = db.execute("SELECT base,status FROM versions WHERE scope=? AND version=?",
                               (registry.scope, version)).fetchone()
        active = db.execute("""SELECT v.* FROM active a JOIN versions v ON a.version=v.version
                            WHERE a.scope=? AND a.item=?""", (registry.scope, item)).fetchone()
        if (candidate is None or candidate["status"] != "staging"
                or candidate["base"] != (active["version"] if active else None)):
            raise ValueError("候选版本读取前发生发布冲突")
        if active is None:
            return []
        if active["status"] != "active":
            raise ValueError("生效版本状态异常")
        return _read_records(client, registry.settings,
                             version_filter(item, active["version"], bool(active["legacy"])))


def _record_chunk(record):
    """仅为回执绑定构造切片副本，不重新生成或归一化旧向量。"""
    chunk = deepcopy(record["metadata"])
    chunk.update({k: deepcopy(v) for k, v in record.items()
                  if k not in {"metadata", "dense", "sparse", "pk"}})
    chunk.update(chunk_id=record["source_chunk_id"],
                 item_document_id=record["document_id"],
                 dense_vector=deepcopy(record["dense"]), sparse_vector=deepcopy(record["sparse"]))
    return chunk


def _verify_records(client, settings, prepared, chunks):
    """发布前核对所有 ID/关联/文本/元数据及双向量；仅容忍 float32 存储舍入。"""
    actual = _read_records(client, settings, version_filter(prepared["item_name"], prepared["import_version"]))
    expected = {c["pk"]: r for c, r in zip(chunks, prepared["records"], strict=True)}
    if {r["pk"] for r in actual} != set(expected):
        raise ValueError("完整回读主键集合不一致")
    for row in actual:
        wanted = expected[row["pk"]]
        for key in wanted:
            if key in {"dense", "sparse"}:
                continue
            if row[key] != wanted[key]:
                raise ValueError("完整回读关联或内容字段不一致")
        if len(row["dense"]) != len(wanted["dense"]) or not all(
            math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=1e-8)
            for a, b in zip(row["dense"], wanted["dense"], strict=True)
        ):
            raise ValueError("完整回读稠密向量不一致")
        left = {int(k): float(v) for k, v in row["sparse"].items()}
        right = {int(k): float(v) for k, v in wanted["sparse"].items()}
        if left.keys() != right.keys() or not all(
            math.isclose(left[k], right[k], rel_tol=1e-6, abs_tol=1e-8) for k in right
        ):
            raise ValueError("完整回读稀疏向量不一致")
    logger.info("[manual_batch_verify_records] 候选全量强一致核验通过 | 切片=%d", len(actual))


def _probe_candidate(client, settings, prepared, chunks):
    """直接 SDK 限定未发布候选做双路探针，不走仅允许生效版本的业务包装器。"""
    row = prepared["records"][0]
    expr = version_filter(prepared["item_name"], prepared["import_version"])
    requests = [AnnSearchRequest([row[field]], field, {"metric_type": "IP", "params": {}}, 1, expr=expr)
                for field in ("dense", "sparse")]
    with _sdk_operation("manual_batch_candidate_hybrid_probe"):
        hits = client.hybrid_search(
            collection_name=settings.milvus_chunk_collection, reqs=requests,
            ranker=WeightedRanker(0.8, 0.2), limit=1,
            output_fields=["pk", "source_chunk_id", "task_id"],
            consistency_level="Strong", timeout=settings.timeout)
    if not hits or not hits[0]:
        raise ValueError("候选版本混合检索探针无命中")
    expected = {c["pk"]: (c["source_chunk_id"], c["task_id"]) for c in chunks}
    for hit in hits[0]:
        entity = hit.get("entity", {})
        pk = entity.get("pk", hit.get("pk", hit.get("id")))
        if pk not in expected or (entity.get("source_chunk_id"), entity.get("task_id")) != expected[pk]:
            raise ValueError("候选版本混合检索探针关联不符")
    logger.info("[manual_batch_candidate_probe] 双路检索通过 | 命中=%d", len(hits[0]))


def _save_backup(state, prepared, chunks, output_dir, counts):
    """原子落盘完整合并候选和当前输入身份；文件不代表候选已经发布。"""
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix="manual_batch_import_", dir=root)) / "union.json"
    payload = {
        "schema_version": 1, "publication_status": "prepared",
        "publication_note": "发布状态以 SQLite active 指针为准；本备份包含完整候选。",
        "input_identity": {k: str(state[k]) if isinstance(state.get(k), Path) else state.get(k)
                           for k in ("task_id", "source_path", "file_title", "item_name", "item_document_id",
                                     "batch_document_key")},
        "import_version": prepared["import_version"], "counts": counts,
        "records": prepared["records"], "chunks": chunks,
    }
    partial = target.with_suffix(".json.part")
    try:
        with partial.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    logger.info("[manual_batch_backup] 完整候选备份已写入 | 路径=%s", target)
    return target


@log_step
def publish_preserving_documents(state, settings, output_dir, client=None) -> dict:
    """当前文件重导入时替换本文件，保留同商品其他手册；仅返回局部更新。"""
    stage, registry, version = "input", None, None
    try:
        document_key = state.get("batch_document_key")
        if not isinstance(document_key, str) or not re.fullmatch(r"[0-9a-f]{64}", document_key):
            raise ValueError("批量文件身份必须为 SHA256")
        local = deepcopy(state)
        for chunk in local.get("chunks", []):
            chunk["batch_document_key"] = document_key
        prepared = prepare_import_chunks(local, settings)
        new_count = len(prepared["records"])
        if not settings.milvus_uri:
            raise ValueError("Milvus 地址未配置")
        stage = "environment"
        client = client if client is not None else milvus_client.get_client(settings)
        ensure_auto_chunk_collection(client, settings, prepared["dimension"])
        registry = VersionRegistry(settings)
        registry.bootstrap(client)
        version = registry.begin(prepared["item_name"])
        stage = "snapshot"
        old_records = _read_base(client, registry, version, prepared["item_name"])
        titles = {r["file_title"] for r in prepared["records"]}
        retained = [r for r in old_records if not (
            r["metadata"].get("batch_document_key") == document_key
            or (not r["metadata"].get("batch_document_key") and r["file_title"] in titles))]
        for row in retained:
            row.pop("pk")
        prepared["records"].extend(retained)
        prepared["chunks"].extend(_record_chunk(r) for r in retained)
        prepared["import_version"] = version
        for record, chunk in zip(prepared["records"], prepared["chunks"], strict=True):
            record["metadata"]["import_version"] = version
            chunk["import_version"] = version
            if len(json.dumps(record["metadata"], ensure_ascii=False, allow_nan=False).encode()) > 65536:
                raise ValueError("合并元数据超过容量")
        documents = len({r["metadata"].get("batch_document_key") or r["file_title"]
                         for r in prepared["records"]})
        counts = {"retained": len(retained), "new": new_count,
                  "replaced": len(old_records) - len(retained),
                  "active": len(prepared["records"]), "documents": documents}
        logger.info("[publish_preserving_documents] 合并候选 | 新片=%d | 保留=%d | 替换=%d | 文档=%d",
                    new_count, counts["retained"], counts["replaced"], documents)
        stage = "insert"
        chunks = insert_auto_chunks(client, prepared, settings)
        stage = "verify"
        _verify_records(client, settings, prepared, chunks)
        _probe_candidate(client, settings, prepared, chunks)
        stage = "backup"
        target = _save_backup(local, prepared, chunks, output_dir, counts)
        current_chunks = chunks[:new_count]
        update = {
            "chunks": current_chunks, "milvus_import_status": "complete",
            "milvus_import_version": version, "milvus_import_warnings": [],
            "milvus_version_db_path": str(registry.path), "milvus_import_result_path": target,
            "chunk_json_path": target, "chunk_storage_status": "stored",
            "chunk_storage_collection": settings.milvus_chunk_collection,
            "chunk_storage_record_ids": [c["pk"] for c in current_chunks],
            "chunk_storage_failed_ids": [], "chunk_storage_skipped_ids": [],
            "chunk_vector_dimension": prepared["dimension"],
            "chunk_storage_stats": {"total": new_count, "stored": new_count, "failed": 0, "skipped": 0,
                                    "batches": math.ceil(counts["active"] / settings.milvus_chunk_batch_size),
                                    "failed_batches": 0},
            "chunk_cleanup_status": "deferred", "chunk_cleanup_stats": {"versions_deleted": 0},
            "batch_import_counts": counts,
            "batch_import_validation": {"full_readback": True, "candidate_hybrid_probe": True},
        }
        stage = "publish"
        try:
            registry.publish(version, target)
        except Exception:
            # 本地提交后回执异常也不能把已生效数据误报为未导入。
            with registry.transaction() as db:
                active = db.execute("SELECT version FROM active WHERE scope=? AND item=?",
                                    (registry.scope, prepared["item_name"])).fetchone()
            if active is None or active[0] != version:
                raise
            logger.warning("[publish_preserving_documents] 发布回执异常，但版本指针已确认生效")
        logger.info("[publish_preserving_documents] 原子发布完成 | 当前文件=%d | 生效切片=%d | 文档=%d",
                    new_count, counts["active"], documents)
        return update
    except Exception as error:
        logger.error("[publish_preserving_documents] 停止 | 阶段=%s | 异常类型=%s", stage, type(error).__name__)
        if registry is not None and version is not None:
            try:
                registry.fail(version)
            except Exception as marking_error:
                logger.warning("[publish_preserving_documents] 候选标记待核验 | 异常类型=%s",
                               type(marking_error).__name__)
        raise ValueError(f"批量手册发布失败，阶段={stage}；未删除旧版本，生效状态以版本表为准") from None
