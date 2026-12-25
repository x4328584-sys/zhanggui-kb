"""发布后按运行清单回收图片。缺少发布凭据或引用核验失败时保留对象。"""
from hashlib import sha256
import json
from pathlib import Path
import re
from time import monotonic
from urllib.parse import unquote

import image_processing as images
from kb.milvus_client import milvus_client
from kb.milvus_versions import VersionRegistry
from workflow_logging import logger, log_step


def _manifest(path, prefix, config):
    raw = path.read_bytes()
    data = json.loads(raw)
    run = path.parent.name
    if (not re.fullmatch("[0-9a-f]{32}", run) or data.get("version_managed") is not True
            or data.get("status") != "completed" or data.get("document_prefix") != prefix
            or data.get("bucket") != config.minio_bucket or data.get("endpoint") != config.minio_endpoint
            or not data.get("objects") or any(not name.startswith(prefix + run + "/") for name in data["objects"])):
        raise ValueError("图片运行清单不匹配")
    return data, sha256(raw).hexdigest()


def _unreferenced(client, settings, runs):
    """按运行目录保守判断，包含非生效片及其他手册，拒绝不完整的扫描。"""
    collection = settings.milvus_chunk_collection
    opts = dict(filter="", consistency_level="Strong", timeout=settings.timeout)
    total = client.query(collection, output_fields=["count(*)"], **opts)[0]["count(*)"]
    if not total:
        raise ValueError("发布后切片集合为空")
    remaining = set(runs)
    seen = set()
    started = last = monotonic()
    logger.info("[image_retention] 开始核验引用 | 总片数=%d | 候选批次=%d", total, len(runs))
    iterator = client.query_iterator(collection, output_fields=["pk", "content", "metadata"], batch_size=512, **opts)
    try:
        while batch := iterator.next():
            for row in batch:
                if row["pk"] in seen or not isinstance(row["metadata"], dict):
                    raise ValueError("切片引用回读异常")
                seen.add(row["pk"])
                text = unquote(row["content"] + json.dumps(row["metadata"], ensure_ascii=False))
                remaining = {run for run in remaining if run not in text}
            now = monotonic()
            if not remaining or len(seen) == total or now - last >= 15:
                logger.info("[image_retention] 核验引用 | 已读=%d/%d | 待核批次=%d | 耗时=%.1fs",
                            len(seen), total, len(remaining), now - started)
                last = now
            if not remaining:
                return set()
    finally:
        iterator.close()
    if len(seen) != total:
        raise ValueError("切片引用回读数量不一致")
    return remaining


@log_step
def _record_and_collect(state, update, settings, config):
    registry = VersionRegistry(settings)
    version = update["milvus_import_version"]
    document = sha256(str(Path(state["source_path"]).resolve()).encode("utf8")).hexdigest()[:24]
    prefix = f"{config.object_prefix}/{document}/"
    folder = Path(state["original_markdown_path"]).resolve().parent / ".image-processing"
    current = Path(state["image_manifest_path"]).resolve(strict=True)
    if current.parent.parent != folder or current.name != "manifest.json":
        raise ValueError("图片清单路径异常")
    data, digest = _manifest(current, prefix, config)
    if data["objects"] != [r["object_name"] for r in state["image_results"]]:
        raise ValueError("本次图片对象与清单不一致")
    # 与版本登记、切换及回收互斥，允许生效版本的读请求继续。
    with registry.transaction("IMMEDIATE") as db:
        if not db.execute("SELECT 1 FROM active WHERE scope=? AND item=? AND version=?",
                          (registry.scope, state["item_name"], version)).fetchone():
            logger.info("[image_retention] 生效版本已变更 | 保留旧图")
            return
        receipt = {"scope": registry.scope, "version": version, "manifest_sha256": digest}
        marker = current.with_name("published.json")
        images.atomic_write_text(marker, json.dumps(receipt))
        if db.execute("SELECT 1 FROM versions WHERE status='staging' OR (scope<>? AND status<>'deleted')",
                      (registry.scope,)).fetchone():
            logger.info("[image_retention] 存在写入中的候选或其他库 | 暂缓清理")
            return
        candidates = {}
        for record in folder.glob("*/published.json"):
            if record == marker or record.resolve() != record:
                continue
            old = json.loads(record.read_bytes())
            if old["scope"] != registry.scope or not db.execute(
                    """SELECT 1 FROM versions WHERE scope=? AND version=? AND status='deleted'
                       AND version NOT IN (SELECT version FROM active)""",
                    (registry.scope, old["version"])).fetchone():
                continue
            manifest, checksum = _manifest(record.with_name("manifest.json"), prefix, config)
            if checksum != old["manifest_sha256"]:
                raise ValueError("旧图片清单已改变")
            candidates[record.parent.name] = record, manifest
        if not candidates:
            logger.info("[image_retention] 已登记图片 | 无已回收版本的旧图")
            return
        safe = _unreferenced(milvus_client.get_client(settings), settings, candidates)
        logger.info("[image_retention] 引用核验完成 | 候选批次=%d | 可清理=%d", len(candidates), len(safe))
        if safe:
            client = images.create_minio_client(config)
            for run in safe:
                record, manifest = candidates[run]
                if images.cleanup_image_objects(client, config, manifest, prefix):
                    logger.warning("[image_retention] 旧图清理未确认 | 保留凭据等待重试")
                else:
                    record.unlink()
                    logger.info("[image_retention] 已清理旧图 | 数量=%d", len(manifest["objects"]))


def after_image_publication(state, update, settings, config):
    """只在切片发布成功后调用，回收失败不能扭转已经确认的发布结果。"""
    if update.get("milvus_import_status") != "complete" or not state.get("image_results"):
        return
    try:
        _record_and_collect(state, update, settings, config)
    except Exception as error:
        logger.warning("[image_retention] 延后旧图清理 | 异常类型=%s", type(error).__name__)
