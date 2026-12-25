"""商品名增强后的切片双路向量：逐批原子绑定，失败批次保留输入副本。"""

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import time
import traceback

from kb.import_process.item_services import ItemRecognitionConfig
from workflow_logging import logger, log_step


@log_step
def vectorize_document_chunks(chunks: list[dict], item_name: str, settings: ItemRecognitionConfig) -> dict:
    """以 item_name + 换行 + 原 content 编码，返回切片及统计的局部状态更新。

    每批独立异常处理：只在整批结果验证通过后绑定；失败批保留原切片副本，继续后续批次。
    不修改 chunks/settings，不截断内容，不写数据库；本次失败以 failed_ids 为准。
    """
    if settings.embedding_backend != "bge_m3":
        raise ValueError("切片双路向量需要 BGE-M3 后端")
    if not isinstance(item_name, str) or not item_name.strip():
        raise ValueError("切片增强需要非空 item_name")
    if not isinstance(chunks, list) or not chunks:
        raise ValueError("切片向量化需要非空 chunks 列表")
    if any(not isinstance(c, dict) or not isinstance(c.get("chunk_id"), str) or not c["chunk_id"].strip() for c in chunks):
        raise ValueError("每个切片必须有有效 chunk_id")
    if len({c["chunk_id"] for c in chunks}) != len(chunks):
        raise ValueError("chunk_id 必须唯一")
    from kb.import_process.bge_embeddings import encode_bge_texts, serialize_bge_vectors

    result = deepcopy(chunks)
    chunk_settings = replace(settings, bge_max_length=settings.bge_chunk_max_length)
    batch_size = settings.bge_batch_size
    stats = {"total": len(chunks), "succeeded": 0, "failed": 0, "batch_size": batch_size,
             "batches": (len(chunks) + batch_size - 1) // batch_size, "failed_batches": 0,
             "max_tokens": settings.bge_chunk_max_length}
    failed_ids = []
    for batch_index, start in enumerate(range(0, len(chunks), batch_size), 1):
        batch = chunks[start:start + batch_size]
        started = time.perf_counter()
        logger.info("[vectorize_document_chunks] 批次开始 | 批次=%d/%d | 本批切片=%d",
                    batch_index, stats["batches"], len(batch))
        try:
            if any(not isinstance(c.get("content"), str) or not c["content"].strip() for c in batch):
                raise ValueError("批次中存在无效切片正文")
            texts = [item_name + "\n" + c["content"] for c in batch]
            vectors = encode_bge_texts(texts, chunk_settings)
            # 不使用 zip 静默丢弃数量不匹配的结果；整批校验通过才开始绑定。
            vectors = serialize_bge_vectors(
                {"dense_vecs": vectors["dense"], "lexical_weights": vectors["sparse"]}, len(batch))
            bound = []
            for offset, chunk in enumerate(batch):
                copy = deepcopy(chunk)
                copy["dense_vector"] = vectors["dense"][offset]
                copy["sparse_vector"] = vectors["sparse"][offset]
                bound.append(copy)
        except Exception as error:
            stats["failed"] += len(batch)
            stats["failed_batches"] += 1
            failed_ids.extend(c["chunk_id"] for c in batch)
            positions = " -> ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in traceback.extract_tb(error.__traceback__))
            logger.error("[vectorize_document_chunks] 批次失败 | 批次=%d/%d | 耗时=%.2fs | 异常类型=%s | 位置=%s",
                         batch_index, stats["batches"], time.perf_counter()-started, type(error).__name__, positions)
            logger.warning("[vectorize_document_chunks] 保留本批原切片，继续后续批次 | 已处理=%d/%d",
                           start + len(batch), len(chunks))
            continue
        result[start:start + len(batch)] = bound
        stats["succeeded"] += len(batch)
        logger.info("[vectorize_document_chunks] 批次完成 | 批次=%d/%d | 已处理=%d/%d | 耗时=%.2fs",
                    batch_index, stats["batches"], start + len(batch), len(chunks), time.perf_counter()-started)
    status = "complete" if not failed_ids else ("partial" if stats["succeeded"] else "failed")
    logger.info("[vectorize_document_chunks] 处理结束 | 成功=%d | 失败=%d | 状态=%s",
                stats["succeeded"], stats["failed"], status)
    return {"chunks": result, "chunk_embedding_status": status,
            "chunk_embedding_stats": stats, "chunk_embedding_failed_ids": failed_ids}
