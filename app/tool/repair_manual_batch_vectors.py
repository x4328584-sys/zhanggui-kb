"""本批次失败长表格的无损恢复；只补失败片向量，不发布切片或修改清单。"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from contextlib import contextmanager
from contextvars import copy_context
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from threading import Event, Thread
import time
import traceback
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import requests
from dotenv import load_dotenv
from kb.import_process.chunk_embeddings import vectorize_document_chunks
from kb.import_process.item_services import load_item_config, upsert_item_record
from kb.import_process.node_document_split import line_offsets
from kb.import_process.node_item_name_recognition import build_item_update
from kb.import_process.bge_embeddings import serialize_bge_vectors
from workflow_logging import configure_logging, logger, log_step, _run_id

STAGE = "node_item_name_recognition"
PROFILE_MAX_TOKENS = 2048


def _atomic_json(path: Path, payload: dict) -> None:
    """同目录完整写出后替换，失败时保留旧文件。"""
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".part", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def _progress(stage: str):
    """长阶段提供定期心跳，不输出状态和业务正文。"""
    started, stopped = time.monotonic(), Event()
    logger.info("[manual_vector_repair] 阶段=%s | 开始", stage)
    def heartbeat():
        while not stopped.wait(20):
            logger.info("[manual_vector_repair] 阶段=%s | 等待中 | 耗时=%.1fs", stage, time.monotonic() - started)
    worker = Thread(target=copy_context().run, args=(heartbeat,), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stopped.set()
        worker.join()
        logger.info("[manual_vector_repair] 阶段=%s | 结束 | 耗时=%.1fs", stage, time.monotonic() - started)


def _manifest_row(manifest_path: Path, index: int) -> dict:
    rows = json.loads(manifest_path.read_bytes())["files"]
    selected = [row for row in rows if row.get("index") == index]
    if len(selected) != 1 or selected[0].get("status") != "failed":
        raise ValueError("target_row_must_be_failed")
    return selected[0]


def _check_source(row: dict) -> Path:
    source = Path(row["source_path"]).resolve(strict=True)
    with source.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != row["sha256"]:
            raise ValueError("source_content_changed")
    return source


def _guard(manifest_path: Path, row: dict, checkpoint: Path, original: bytes) -> None:
    """只检查目标行，不要求其他文件进度或整个清单静止。"""
    latest = _manifest_row(manifest_path, row["index"])
    if any(latest.get(key) != row.get(key) for key in ("index", "task_id", "source_path", "filename", "sha256", "stage")):
        raise ValueError("manifest_target_changed")
    if checkpoint.read_bytes() != original:
        raise ValueError("checkpoint_changed")


def _chunk_id(source: str, start: int, end: int, content: str) -> str:
    return sha256(f"{source}\0{start}\0{end}\0{content}".encode("utf8")).hexdigest()[:24]


def _validate_backup(backup: dict, state: dict, settings) -> None:
    """核对主体阶段的完整或部分备份，拒绝混用任务、切片或向量配置。"""
    if not isinstance(backup, dict):
        raise ValueError("invalid_item_backup")
    status = backup.get("chunk_embedding_status")
    if (backup.get("task_id") != state["task_id"]
            or Path(backup.get("source_path", "")).resolve() != Path(state["source_path"]).resolve()
            or backup.get("file_title") != state["file_title"]
            or backup.get("item_recognition_source") != "llm"
            or backup.get("item_storage_status") != "stored"
            or status not in ("partial", "complete")
            or backup.get("item_missing_settings") != []):
        raise ValueError("partial_backup_identity_or_status_mismatch")
    original, chunks = state["chunks"], backup.get("chunks")
    if not isinstance(chunks, list) or len(chunks) != len(original):
        raise ValueError("partial_backup_chunk_count_mismatch")
    expected = build_item_update(state, backup["item_name"], backup["item_aliases"], "llm")
    for key in ("item_id", "item_document_id", "item_name", "item_aliases"):
        if backup.get(key) != expected[key]:
            raise ValueError("partial_backup_item_identity_mismatch")
    missing_ids = []
    for before, chunk in zip(expected["chunks"], chunks):
        if (not isinstance(chunk, dict) or set(chunk) - set(before) - {"dense_vector", "sparse_vector"}
                or any(chunk.get(key) != value for key, value in before.items())):
            raise ValueError("partial_backup_chunk_content_or_metadata_mismatch")
        missing_dense, missing_sparse = not chunk.get("dense_vector"), not chunk.get("sparse_vector")
        if missing_dense or missing_sparse:
            if missing_dense != missing_sparse:
                raise ValueError("partial_vector_must_not_be_discarded")
            missing_ids.append(chunk["chunk_id"])
        else:
            serialize_bge_vectors({"dense_vecs": [chunk["dense_vector"]], "lexical_weights": [chunk["sparse_vector"]]}, 1)
    failed = backup.get("chunk_embedding_failed_ids")
    stats = backup.get("chunk_embedding_stats", {})
    if (not isinstance(failed, list) or len(failed) != len(set(failed)) or set(failed) != set(missing_ids)
            or not isinstance(stats, dict)
            or (status == "partial" and not 0 < len(failed) < len(chunks))
            or (status == "complete" and (failed or stats.get("failed_batches", 0) != 0))
            or any(type(stats.get(key)) is not int for key in ("total", "succeeded", "failed", "max_tokens"))
            or stats.get("max_tokens") != settings.bge_chunk_max_length
            or stats.get("total") != len(chunks) or stats.get("failed") != len(failed)
            or stats.get("succeeded") != len(chunks) - len(failed)):
        raise ValueError("partial_backup_failed_ids_or_stats_mismatch")
    if status == "complete":
        if (backup.get("schema_version") != 2
                or backup.get("previous_chunk_json_path") != str(state.get("chunk_json_path", ""))
                or backup.get("statistics") != state.get("split_stats", {})):
            raise ValueError("complete_backup_split_mismatch")
        from kb.import_process.milvus_auto_import import prepare_import_chunks
        prepare_import_chunks(backup, settings)
    serialize_bge_vectors({"dense_vecs": [backup["item_dense_vector"]],
                           "lexical_weights": [backup["item_sparse_vector"]]}, 1)


@log_step
def _load_inputs(manifest_path: Path, index: int, settings) -> tuple:
    row = _manifest_row(manifest_path, index)
    source = _check_source(row)
    directory = manifest_path.parent / "tasks" / f"{index:03d}"
    checkpoint = directory / "checkpoint.json"
    original = checkpoint.read_bytes()
    payload = json.loads(original)
    state, done = payload["state"], payload["completed_stages"]
    if (not isinstance(done, list) or not done or done[-1] != "node_document_split"
            or len(done) != len(set(done)) or STAGE in done
            or state.get("task_id") != row.get("task_id")
            or Path(state.get("source_path", "")).resolve() != source
            or not state.get("file_title")):
        raise ValueError("checkpoint_identity_or_stage_mismatch")
    chunks = state.get("chunks", [])
    position, identifiers = 0, set()
    markdown = state.get("markdown")
    if not isinstance(markdown, str) or not chunks or "".join(c["content"] for c in chunks) != markdown:
        raise ValueError("checkpoint_markdown_coverage_mismatch")
    offsets = line_offsets(markdown)
    for number, chunk in enumerate(chunks):
        start, end, content = chunk["start_char"], chunk["end_char"], chunk["content"]
        if (start != position or end != start + len(content) or chunk.get("index") != number
                or chunk.get("char_count") != len(content) or not content.strip()
                or Path(chunk["source_path"]).resolve() != source or chunk.get("file_title") != state["file_title"]
                or chunk["chunk_id"] != _chunk_id(chunk["source_path"], start, end, content)
                or chunk["chunk_id"] in identifiers
                or chunk["start_line"] != bisect_right(offsets, start)
                or chunk["end_line"] != bisect_right(offsets, max(start, end - 1))):
            raise ValueError("checkpoint_chunk_identity_or_coordinates_mismatch")
        identifiers.add(chunk["chunk_id"])
        position = end
    candidates = sorted(directory.glob("items_*/chunks.json"), key=lambda path: path.stat().st_mtime_ns, reverse=True)
    partial = None
    for candidate in candidates:
        try:
            backup = json.loads(candidate.read_bytes())
            _validate_backup(backup, state, settings)
        except (ValueError, KeyError, TypeError, RuntimeError) as error:
            logger.warning("[manual_vector_repair] 跳过无效备份 | 异常类型=%s | 位置=_load_inputs", type(error).__name__)
            continue
        logger.info("[manual_vector_repair] 备份校验完成 | 总片数=%d | 失败片数=%d", len(chunks), len(backup["chunk_embedding_failed_ids"]))
        if backup["chunk_embedding_status"] == "complete":
            return row, checkpoint, original, payload, candidate, backup
        if partial is None:
            partial = candidate, backup
    if partial:
        return row, checkpoint, original, payload, *partial
    raise ValueError("no_valid_item_backup")


def _token_count(tokenizer, text: str) -> int:
    return len(tokenizer(text, add_special_tokens=True, truncation=False)["input_ids"])


def _split_content(content: str, prefix: str, tokenizer, max_tokens: int) -> list[str]:
    """优先完整表格行/换行；必要时按字符边界缩小，逐片真实计数，绝不截断。"""
    parts, offset = [], 0
    while offset < len(content):
        remaining = content[offset:]
        if _token_count(tokenizer, prefix + remaining) <= max_tokens:
            parts.append(remaining)
            break
        last_nonspace = len(remaining.rstrip())
        cut = 0
        for match in re.finditer(r"</tr\s*>|\r\n|\r|\n", remaining, re.IGNORECASE):
            boundary = match.end()
            if boundary >= last_nonspace:
                break
            candidate = remaining[:boundary]
            if candidate.strip() and _token_count(tokenizer, prefix + candidate) <= max_tokens:
                cut = boundary
            elif candidate.strip():
                break
        if not cut:
            low, high = 1, last_nonspace - 1
            while low <= high:
                midpoint = (low + high) // 2
                if _token_count(tokenizer, prefix + remaining[:midpoint]) <= max_tokens:
                    cut, low = midpoint, midpoint + 1
                else:
                    high = midpoint - 1
            logger.debug("[manual_vector_repair] 使用字符边界处理超长单行")
        if not cut or not remaining[:cut].strip():
            raise ValueError("cannot_split_without_empty_or_overflow_chunk")
        parts.append(remaining[:cut])
        offset += cut
    if "".join(parts) != content or any(not p.strip() or _token_count(tokenizer, prefix + p) > max_tokens for p in parts):
        raise ValueError("split_coverage_or_token_limit_mismatch")
    return parts


@log_step
def split_failed_chunks(chunks: list[dict], item_name: str, tokenizer, max_tokens: int,
                        max_chars: int = 1200) -> tuple[list[dict], dict]:
    """只替换缺双向量的超长 HTML 片；成功片向量原样复制，重排全局 index。"""
    markdown = "".join(chunk["content"] for chunk in chunks)
    offsets, result, replacements = line_offsets(markdown), [], {}
    for original in chunks:
        if original.get("dense_vector") and original.get("sparse_vector"):
            result.append(deepcopy(original))
            continue
        content = original["content"]
        if (original.get("dense_vector") or original.get("sparse_vector")
                or not re.search(r"<table\b", content, re.IGNORECASE) or re.search(r"!\[[^\]]*\]\(", content)
                or _token_count(tokenizer, item_name + "\n" + content) <= max_tokens):
            raise ValueError("failed_chunk_is_not_supported_oversized_html")
        parts = _split_content(content, item_name + "\n", tokenizer, max_tokens)
        children, position = [], original["start_char"]
        for part_index, part in enumerate(parts, 1):
            end = position + len(part)
            child = deepcopy(original)
            child_id = _chunk_id(original["source_path"], position, end, part)
            child.update(chunk_id=child_id, content=part, start_char=position, end_char=end,
                         start_line=bisect_right(offsets, position), end_line=bisect_right(offsets, max(position, end - 1)),
                         char_count=len(part), oversized=len(part) > max_chars,
                         parent_source_chunk_id=original["chunk_id"], repair_part_index=part_index,
                         repair_part_count=len(parts), repair_original_index=original["index"],
                         repair_token_count=_token_count(tokenizer, item_name + "\n" + part))
            if "source_chunk_id" in child:
                child["source_chunk_id"] = child_id
            child.pop("dense_vector", None)
            child.pop("sparse_vector", None)
            result.append(child)
            children.append(child_id)
            position = end
        if position != original["end_char"] or len(children) < 2:
            raise ValueError("replacement_coordinates_mismatch")
        replacements[original["chunk_id"]] = children
    for index, chunk in enumerate(result):
        chunk["index"] = index
    if ("".join(chunk["content"] for chunk in result) != markdown
            or len({chunk["chunk_id"] for chunk in result}) != len(result)):
        raise ValueError("replacement_coverage_or_identity_mismatch")
    logger.info("[manual_vector_repair] 无损拆分完成 | 原片数=%d | 替换父片=%d | 新片数=%d | 最终片数=%d",
                len(chunks), len(replacements), sum(map(len, replacements.values())), len(result))
    return result, replacements


@log_step
def repair_batch_vectors(manifest_path: Path, index: int, settings, *, tokenizer=None) -> dict:
    """完整备份直接恢复，部分备份补片并同步关联，原子提交断点且不修改清单。"""
    started = time.monotonic()
    manifest_path = Path(manifest_path).resolve(strict=True)
    if settings.embedding_backend != "bge_m3" or settings.bge_chunk_max_length != PROFILE_MAX_TOKENS:
        raise ValueError("repair_requires_original_bge_2048_profile")
    if not settings.milvus_uri:
        raise ValueError("item_metadata_sync_requires_milvus_api")
    settings = replace(settings, bge_device="cpu", bge_fp16=False, bge_batch_size=1)
    directory = manifest_path.parent / "tasks" / f"{index:03d}"
    lock = directory / ".vector-repair.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    try:
        row, checkpoint, original, payload, backup_path, backup = _load_inputs(manifest_path, index, settings)
        if backup["chunk_embedding_status"] == "complete":
            # 只接收本阶段字段，恢复路径由实际通过校验的文件确定。
            fields = ("item_name", "item_aliases", "item_id", "item_document_id", "item_recognition_source",
                      "item_storage_status", "item_missing_settings", "item_warnings", "item_sparse",
                      "item_dense_vector", "item_sparse_vector", "chunk_embedding_status",
                      "chunk_embedding_failed_ids", "chunk_embedding_stats", "chunks")
            state = {**payload["state"], **{key: backup[key] for key in fields if key in backup},
                     "item_result_path": str(backup_path), "chunk_json_path": str(backup_path)}
            _guard(manifest_path, row, checkpoint, original)
            _check_source(row)
            _atomic_json(checkpoint, {"state": state, "completed_stages": [*payload["completed_stages"], STAGE]})
            logger.info("[manual_vector_repair] 完整备份恢复 | 复用=%d | 新编码=0 | 断点=%s | 耗时=%.1fs",
                        len(state["chunks"]), checkpoint, time.monotonic() - started)
            return {"index": index, "status": "complete", "reused_chunks": len(state["chunks"]),
                    "replacement_chunks": 0, "original_item_backup": str(backup_path)}
        if tokenizer is None:
            with _progress("load_local_tokenizer"):
                from transformers import AutoTokenizer
                tokenizer = AutoTokenizer.from_pretrained(settings.bge_model_path, local_files_only=True, trust_remote_code=False)
        with _progress("split_failed_html"):
            chunks, replacements = split_failed_chunks(backup["chunks"], backup["item_name"], tokenizer, settings.bge_chunk_max_length)
        retry = [chunk for chunk in chunks if chunk.get("parent_source_chunk_id") in replacements]
        with _progress("cpu_vectorize_replacements"):
            vectors = vectorize_document_chunks(retry, backup["item_name"], settings)
        if (vectors.get("chunk_embedding_status") != "complete" or vectors.get("chunk_embedding_failed_ids")
                or len(vectors.get("chunks", [])) != len(retry)):
            raise ValueError("replacement_vectors_incomplete")
        encoded = {}
        for before, after in zip(retry, vectors["chunks"]):
            if any(after.get(key) != value for key, value in before.items()):
                raise ValueError("replacement_vector_metadata_changed")
            serialize_bge_vectors({"dense_vecs": [after["dense_vector"]], "lexical_weights": [after["sparse_vector"]]}, 1)
            encoded[after["chunk_id"]] = after
        chunks = [deepcopy(encoded.get(chunk["chunk_id"], chunk)) for chunk in chunks]
        result_path = directory / "repair_result.json"
        update = {key: deepcopy(value) for key, value in backup.items()
                  if key not in {"schema_version", "statistics", "previous_chunk_json_path"}}
        stats = deepcopy(backup["chunk_embedding_stats"])
        stats.update(total=len(chunks), succeeded=len(chunks), failed=0, failed_batches=0,
                     batch_size=1, batches=len(chunks), max_tokens=settings.bge_chunk_max_length,
                     reused=len(backup["chunks"]) - len(replacements), repaired=len(retry))
        update.update(chunks=chunks, chunk_embedding_status="complete", chunk_embedding_failed_ids=[],
                      chunk_embedding_stats=stats, item_result_path=str(result_path), chunk_json_path=str(result_path))
        state = {**deepcopy(payload["state"]), **update}
        sizes = [chunk["char_count"] for chunk in chunks]
        state["split_stats"] = {**state.get("split_stats", {}), "total_chunks": len(chunks),
                                "total_chars": sum(sizes), "min_chars": min(sizes), "max_chars": max(sizes),
                                "average_chars": round(sum(sizes) / len(sizes), 2),
                                "oversized_chunks": sum(chunk["oversized"] for chunk in chunks),
                                "short_chunks": sum(size < 200 for size in sizes)}
        checkpoint_backup = directory / f"checkpoint.before_vector_repair_{uuid4().hex}.json"
        report = {"index": index, "status": "vectors_complete_metadata_sync_pending", "created_at": datetime.now().isoformat(),
                  "source_file_sha256": row["sha256"], "original_checkpoint_sha256": sha256(original).hexdigest(),
                  "original_checkpoint_backup": str(checkpoint_backup), "original_item_backup": str(backup_path),
                  "original_chunks": len(backup["chunks"]), "reused_chunks": stats["reused"],
                  "replacement_chunks": len(retry), "total_chunks": len(chunks), "parent_replacements": replacements,
                  "embedding_profile_max_tokens": settings.bge_chunk_max_length, "device": "cpu"}
        state["manual_vector_repair"] = report
        done = [*payload["completed_stages"], STAGE]
        record = {"id": state["item_document_id"], "item_id": state["item_id"], "item_name": state["item_name"],
                  "file_title": state["file_title"], "source_path": str(Path(state["source_path"]).resolve()),
                  "search_text": "\n".join([state["item_name"], *state["item_aliases"]]),
                  "dense": state["item_dense_vector"], "sparse": state["item_sparse_vector"],
                  "metadata": {"aliases": state["item_aliases"], "chunk_ids": [chunk["chunk_id"] for chunk in chunks],
                               "recognition_source": "llm", "task_id": state["task_id"]}}
        _guard(manifest_path, row, checkpoint, original)
        _check_source(row)
        with checkpoint_backup.open("xb") as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
        _atomic_json(result_path, {"schema_version": 3, **state, "completed_stages": done})
        with _progress("sync_item_chunk_ids"):
            with requests.Session() as session:
                session.trust_env = False
                upsert_item_record(record, settings, session)
        _guard(manifest_path, row, checkpoint, original)
        _check_source(row)
        report.update(status="complete", elapsed_seconds=round(time.monotonic() - started, 2))
        _atomic_json(result_path, {"schema_version": 3, **state, "completed_stages": done})
        # 在写完大体积恢复备份之后再次检查，避免覆盖此期间已被其他进程更新的断点。
        _guard(manifest_path, row, checkpoint, original)
        _check_source(row)
        _atomic_json(checkpoint, {"state": state, "completed_stages": done})
        logger.info("[manual_vector_repair] 完成 | 复用=%d | 新编码=%d | 最终片数=%d | 输出位置=%s | 耗时=%.1fs",
                    stats["reused"], len(retry), len(chunks), result_path, time.monotonic() - started)
        return report
    finally:
        lock.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("index", type=int)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    configure_logging(args.manifest.resolve().parent)
    token = _run_id.set(f"manual-vector-repair-{args.index}")
    try:
        repair_batch_vectors(args.manifest, args.index, load_item_config())
    except Exception as error:
        locations = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in traceback.extract_tb(error.__traceback__))
        logger.error("[manual_vector_repair] 恢复失败 | 异常类型=%s | 位置=%s", type(error).__name__, locations)
        return 1
    finally:
        _run_id.reset(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
