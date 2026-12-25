"""安全版本入库：预检 → 登记候选 → 插入/核验 → 备份 → 原子发布。"""
import json
import os
from pathlib import Path
import tempfile

from kb.import_process.item_services import ItemRecognitionConfig, load_item_config
from kb.import_process.milvus_auto_import import (
    prepare_import_chunks, ensure_auto_chunk_collection, insert_auto_chunks,
)
from kb.milvus_client import milvus_client
from kb.milvus_versions import VersionRegistry
from state import WorkflowState
from workflow_logging import logger, log_step

@log_step
def save_import_backup(state: WorkflowState, update: dict, output_dir: str | Path) -> Path:
    """在独立目录原子保存切片、主体关联和最终入库状态，不覆盖已有备份。"""
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    target = Path(tempfile.mkdtemp(prefix="milvus_import_", dir=root)) / "chunks.json"
    payload = {key: str(value) if isinstance(value, Path) else value for key, value in state.items()
               if key in {"chunks", "file_title", "source_path", "task_id"}
               or key.startswith(("item_", "chunk_", "milvus_import_"))}
    payload.update(update)
    payload.update(previous_chunk_json_path=str(state.get("chunk_json_path") or ""), schema_version=6,
                   milvus_import_status="prepared",
                   publication_note="本文件在发布前写入；生效状态以 SQLite 版本登记表为准")
    partial = target.with_suffix(".json.part")
    try:
        with partial.open("w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    logger.info("[save_import_backup] 候选版本备份 | 路径=%s", target)
    return target


@log_step
def node_import_milvus(state: WorkflowState, *, settings: ItemRecognitionConfig | None = None,
                       output_dir: str | Path = "outputs", client=None) -> dict:
    """同主体新版本完整入库后才发布，失败不主动删除旧数据；返回局部状态。"""
    stage = "input"
    registry = version = None
    try:
        settings = settings or load_item_config()
        logger.info("[node_import_milvus] 阶段=1/5 全量输入与向量校验")
        prepared = prepare_import_chunks(state, settings)
        if not settings.milvus_uri:
            raise ValueError("MILVUS_URI 未配置")
        stage = "environment"
        logger.info("[node_import_milvus] 阶段=2/5 连接并准备AutoID集合")
        client = client if client is not None else milvus_client.get_client(settings)
        ensure_auto_chunk_collection(client, settings, prepared["dimension"])
        stage = "version"
        logger.info("[node_import_milvus] 阶段=3/5 登记候选版本并保留旧数据")
        registry = VersionRegistry(settings)
        registry.bootstrap(client)
        warnings = []
        cleaned = 0
        try:
            cleaned = registry.cleanup(client)
        except Exception as error:
            logger.warning("[node_import_milvus] 延迟清理失败，可下次重试 | 异常类型=%s", type(error).__name__)
            warnings.append("过期版本清理失败，已保留并等待重试")
        version = registry.begin(prepared["item_name"])
        prepared["import_version"] = version
        for chunk, record in zip(prepared["chunks"], prepared["records"], strict=True):
            chunk["import_version"] = version
            record["metadata"]["import_version"] = version
            if len(json.dumps(record["metadata"], ensure_ascii=False, allow_nan=False).encode()) > 65536:
                raise ValueError("附加版本后的元数据超过容量")
        stage = "insert"
        logger.info("[node_import_milvus] 阶段=4/5 批量插入与回读校验")
        chunks = insert_auto_chunks(client, prepared, settings)
        stage = "state"
        logger.info("[node_import_milvus] 阶段=5/5 保存候选备份并事务发布")
        count = len(chunks)
        update = {"chunks": chunks, "milvus_import_status": "complete", "milvus_import_warnings": warnings,
                  "milvus_import_version": version, "milvus_version_db_path": str(registry.path),
                  "chunk_storage_status": "stored", "chunk_storage_collection": settings.milvus_chunk_collection,
                  "chunk_storage_stats": {"total": count, "stored": count, "failed": 0, "skipped": 0,
                                          "batches": (count + settings.milvus_chunk_batch_size - 1)//settings.milvus_chunk_batch_size,
                                          "failed_batches": 0},
                  "chunk_storage_record_ids": [c["pk"] for c in chunks],
                  "chunk_storage_failed_ids": [], "chunk_storage_skipped_ids": [],
                  "chunk_cleanup_status": "deferred", "chunk_cleanup_stats": {"versions_deleted": cleaned},
                  "chunk_vector_dimension": prepared["dimension"]}
        target = save_import_backup(state, update, output_dir)
        update.update(milvus_import_result_path=target, chunk_json_path=target)
        stage = "publish"
        registry.publish(version, target)
        return update
    except Exception as error:
        logger.error("[node_import_milvus] 立即终止 | 阶段=%s | 异常类型=%s", stage, type(error).__name__)
        if registry is not None and version is not None:
            try:
                registry.fail(version)
            except Exception as marking_error:
                logger.warning("[node_import_milvus] 候选标记失败，需检查版本表 | 异常类型=%s", type(marking_error).__name__)
        raise ValueError(f"Milvus切片入库失败，阶段={stage}；未执行同名旧数据删除，生效版本以版本表为准") from None
