"""掌柜智库发布备份核对。默认只读原版本库，绝不请求之前的 IP。"""
from collections import Counter
from contextlib import contextmanager
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import tempfile
import time

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
PRIVATE = ROOT / ".local/recovery"
sys.path.insert(0, str(ROOT))


def require(value, reason):
    if not value:
        raise ValueError(reason)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def snapshot(env):
    scope = hashlib.sha256(json.dumps([env["MILVUS_URI"].rstrip("/"),
        env["MILVUS_DATABASE"], env["MILVUS_CHUNK_COLLECTION"]]).encode()).hexdigest()
    dbfile = (ROOT / env["MILVUS_VERSION_DB"]).resolve()
    db = sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True)
    try:
        rows = db.execute("""SELECT a.version, a.item, v.backup, v.status, v.item, v.scope
            FROM active a LEFT JOIN versions v ON v.version=a.version
            WHERE a.scope=? ORDER BY a.version""", (scope,)).fetchall()
    finally:
        db.close()
    require(rows, "原地址对应的版本清单为空")
    for version, name, backup, status, item, stored in rows:
        require(stored == scope and status == "active" and name == item and backup,
                "版本指针和备份不一致")
        p = Path(backup).resolve(strict=True)
        require(p.is_relative_to(ROOT / "outputs") and p.name in ("union.json", "chunks.json"),
                "备份文件超出允许范围")
        yield version, name, p


def _verified_json(path, expected=None):
    """计算摘要和解析共用同一份字节，避免检查后重新打开文件。"""
    raw = path.read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    require(expected is None or checksum == expected, "恢复材料已变更")
    return json.loads(raw.decode("utf-8-sig")), checksum


def _headers(path, data, checkpoints, expected):
    """按文档和任务找回每份手册的主体信息，绝不从备份内容拼接文件路径。"""
    primary = path.parent.parent / "checkpoint.json"
    files = [primary]
    wanted = {(r["document_id"], r["task_id"]) for r in data["records"]}
    if len(wanted) > 1:
        tasks = primary.parent.parent
        others = set(tasks.glob("*/checkpoint.json"))
        if tasks.name == "tasks":
            others.update((ROOT / "outputs/manuals_batch").glob("*/tasks/*/checkpoint.json"))
        files.extend(sorted(others - {primary}))
    result = {}
    for file in files:
        require(file.resolve(strict=True) == file and file.is_relative_to(ROOT / "outputs"),
                "断点路径异常")
        key_path = str(file.relative_to(ROOT))
        if expected is not None and key_path not in expected:
            require(file != primary, "缺少当前断点摘要")
            continue
        payload, checksum = _verified_json(file, expected[key_path] if expected is not None else None)
        state = payload["state"]
        key = (state.get("item_document_id"), state.get("task_id"))
        if file == primary:
            identity = data["input_identity"]
            require(key in wanted and all(identity[k] == state.get(k) for k in
                    ("item_document_id", "task_id", "source_path", "file_title", "item_name",
                     "batch_document_key")), "当前断点与发布身份不符")
        if key not in wanted:
            continue
        require(key not in result, "同一文档与任务有重复断点")
        checkpoints[key_path] = checksum
        result[key] = {k: v for k, v in state.items() if k.startswith("item_") or k in
                       {"file_title", "source_path", "task_id", "batch_document_key"}}
    require(set(result) == wanted, "缺少保留手册的来源断点")
    require(expected is None or checkpoints == expected, "来源断点清单不一致")
    return result


def document_states(state):
    """按原始文档分组，单文件备份仍走原单文档约束。"""
    if "item_documents" not in state:
        return [state]
    groups = {}
    for head in state["item_documents"]:
        key = head["item_document_id"]
        require(key and key not in groups, "文档主键重复")
        groups[key] = {**head, "chunks": []}
    for chunk in state["chunks"]:
        group = groups.get(chunk["item_document_id"])
        require(group and chunk["task_id"] == group["task_id"], "文档及任务归属不一致")
        group["chunks"].append(chunk)
    require(groups and all(g["chunks"] for g in groups.values()), "手册切片为空")
    return list(groups.values())


def load_state(version, name, path, *, metadata=None, expected=None):
    if expected is not None:
        require(expected["version"] == version and expected["backup"] == str(path.relative_to(ROOT))
                and expected.get("sha256"), "备份版本或路径不一致")
    data, checksum = _verified_json(path, expected["sha256"] if expected is not None else None)
    checkpoints = {}
    if path.name == "union.json":
        require(data["import_version"] == version and data["chunks"] and
                len(data["chunks"]) == len(data["records"]), "合并备份版本不一致")
        pinned = expected.get("checkpoints") if expected is not None else None
        require(expected is None or (isinstance(pinned, dict) and pinned and all(pinned.values())),
                "缺少断点摘要，请重新离线核对")
        headers = _headers(path, data, checkpoints, pinned)
        for r, c in zip(data["records"], data["chunks"], strict=True):
            head = headers[(r["document_id"], r["task_id"])]
            require(r["metadata"]["import_version"] == version and
                    r["document_id"] == c["item_document_id"] and
                    r["source_chunk_id"] == c["source_chunk_id"] and r["content"] == c["content"]
                    and r["source_path"] == str(head.get("source_path") or "")
                    and all(r[k] == c[k] == head[k] for k in ("item_name","item_id","task_id","file_title"))
                    and r["metadata"].get("batch_document_key") == c.get("batch_document_key")
                    == head.get("batch_document_key"), "合并记录与切片不一致")
        state = {**next(iter(headers.values())), "chunks": data["chunks"],
                 "item_documents": list(headers.values())}
    else:
        state = data
        require(data["milvus_import_version"] == version, "单文件备份版本不一致")
    for doc in document_states(state):
        require(doc["item_name"] == name and doc["item_id"] == state["item_id"] and
                len(doc["item_dense_vector"]) == 1024 and doc["item_sparse_vector"], "主体向量缺失或归属不符")
        require(doc["chunks"] and all(c.get("import_version") == version and
                c["item_name"] == name and c["item_document_id"] == doc["item_document_id"]
                and c["task_id"] == doc["task_id"] for c in doc["chunks"]), "切片归属不一致")
    if metadata is not None:
        metadata.update(sha256=checksum, checkpoints=checkpoints)
    return state


def _image_entries(data):
    for result in data["results"]:
        require(isinstance(result, dict), "图片清单条目无效")
        key, sha = result.get("object_name"), result.get("sha256")
        require(isinstance(key, str) and key.startswith("zhanggui-images/")
                and ".." not in key.split("/") and "?" not in key and "\\" not in key,
                "对象键不合法")
        require(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{64}", sha), "图片哈希无效")
        yield key, sha


def collect_images(folder, bucket):
    images = {}
    for manifest in folder.rglob("*.images.json"):
        data = read(manifest)
        require(data["bucket"] == bucket and data["status"] == "completed", "图片清单不完整")
        for key, sha in _image_entries(data):
            require(images.setdefault(key, sha) == sha, "同名图片哈希冲突")
    return images


def _document_key(entry):
    filename = entry.get("filename")
    checksum = entry.get("sha256")
    require(isinstance(filename, str) and filename and isinstance(checksum, str) and checksum,
            "手册清单缺少文件名或哈希")
    return hashlib.sha256((filename.casefold() + "\n" + checksum).encode()).hexdigest()


def _progress(values, phase):
    next_log = time.monotonic() + 10
    for count, value in enumerate(values, 1):
        now = time.monotonic()
        if now >= next_log:
            print(f"[INFO] {phase}，进度 {count}", flush=True)
            next_log = now + 10
        yield value


def _load_batch_manifests(batch_root):
    root = batch_root.resolve(strict=True)
    manifests = {}
    origins = {}
    paths = _progress(root.glob("*/manifest.json"), "枚举批次清单")
    for path in _progress(sorted(paths), "加载批次清单"):
        resolved = path.resolve(strict=True)
        require(resolved.is_relative_to(root), "批次清单超出目录")
        folder = resolved.parent
        data = read(resolved)
        files = data.get("files")
        require(isinstance(files, list), "批次清单文件列表无效")
        manifests[folder] = data
        by_path = {}
        for entry in _progress(files, "核对批次来源"):
            require(isinstance(entry, dict) and entry.get("source_path"), "批次清单条目无效")
            src = Path(entry["source_path"]).resolve(strict=False)
            if src.is_relative_to(folder):
                require(src not in by_path, "原批次清单来源路径重复")
                by_path[src] = entry
        origins[folder] = by_path
    return root, manifests, origins


# 清单核对和恢复重写共用。扩展名后只允许查询串或完整的地址结束边界。
IMAGE_REF = re.compile(r"https?://[^/\s()]+/zhanggui-images/(zhanggui-images/[a-f0-9]{24}/"
                       r"[a-f0-9]{32}/[a-f0-9]{64}\.(?:jpg|jpeg|png|webp))"
                       r"(?:\?[^)\s\]<>\"']*)?(?=$|[)\s\]<>\"'])")


def _extract_image_keys(state):
    keys = set()
    for chunk in state.get("chunks") or ():
        content = chunk.get("content")
        if isinstance(content, str):
            keys.update(IMAGE_REF.findall(content))
            # 与 restore.rewrite 同口径：仍有未识别的图片地址时拒绝，避免引用漏检。
            require("/zhanggui-images/zhanggui-images/" not in IMAGE_REF.sub("", content),
                    "正文存在无法识别的图片地址")
    return keys


def _index_output_images(outputs_root, bucket):
    started = time.monotonic()
    print("[INFO] 开始索引原始任务图片清单", flush=True)
    index = {}
    scanned = 0
    root = outputs_root.resolve(strict=True)
    paths = _progress(root.rglob("*"), "扫描图片清单目录")
    manifests = sorted(path for path in paths if path.match("*.images.json"))
    for manifest in _progress(manifests, "索引原始图片清单"):
        resolved = manifest.resolve(strict=True)
        if not resolved.is_relative_to(root):
            continue
        rel_parts = resolved.relative_to(root).parts
        if rel_parts and rel_parts[0] == "rebuilt":
            continue
        data = read(resolved)
        if data.get("bucket") != bucket or data.get("status") != "completed":
            continue
        scanned += 1
        folder = resolved.parent.parent if resolved.parent.name == "images" else resolved.parent
        for key, sha in _image_entries(data):
            require(index.setdefault(key, (folder, sha))[1] == sha, "同名图片哈希冲突")
    print(f"[INFO] 原始任务图片清单 {scanned} 份，对象 {len(index)} 个，耗时 {time.monotonic()-started:.1f}s",
          flush=True)
    return index


def _verify_batch_pdfs(batch_root):
    if not batch_root.exists():
        print("[WARNING] 批次目录不存在，跳过手册 PDF 核对", flush=True)
        return [], 0
    started = time.monotonic()
    next_log = started + 10
    print("[INFO] 开始核对批次手册 PDF", flush=True)
    root, manifests, origins = _load_batch_manifests(batch_root)
    sources = []
    cross_batch = 0
    seen_entries = set()
    for folder, data in manifests.items():
        for entry in data["files"]:
            source = Path(entry["source_path"]).resolve(strict=True)
            require((folder, source) not in seen_entries, "批次清单来源路径重复")
            seen_entries.add((folder, source))
            expected_sha = entry.get("sha256")
            require(isinstance(expected_sha, str) and expected_sha, "原始手册缺少哈希")
            if source.is_relative_to(folder):
                require(digest(source) == expected_sha, "原始手册哈希错误")
                if "batch_document_key" in entry:
                    require(entry["batch_document_key"] == _document_key(entry), "原始手册文档标识不一致")
            else:
                require(source.is_relative_to(root), "跨批次手册超出批次目录")
                parts = source.relative_to(root).parts
                require(len(parts) >= 2, "跨批次手册缺少原批次目录")
                origin_dir = (root / parts[0]).resolve()
                require(origin_dir != folder and origin_dir in origins, "跨批次手册缺少原批次清单")
                origin_entry = origins[origin_dir].get(source)
                require(origin_entry is not None, "跨批次手册未在原批次清单登记")
                require(digest(source) == expected_sha == origin_entry.get("sha256"),
                        "跨批次手册哈希不一致")
                doc_key = _document_key(entry)
                origin_key = _document_key(origin_entry)
                require(entry.get("filename") == origin_entry.get("filename") and doc_key == origin_key,
                        "跨批次手册文档标识不一致")
                if "batch_document_key" in entry:
                    require(entry["batch_document_key"] == doc_key, "跨批次手册文档标识不一致")
                if "batch_document_key" in origin_entry:
                    require(origin_entry["batch_document_key"] == origin_key, "原批次手册文档标识不一致")
                cross_batch += 1
            sources.append(expected_sha)
            now = time.monotonic()
            if now >= next_log:
                print(f"[INFO] 已核对手册 PDF {len(sources)}，跨批次引用 {cross_batch}", flush=True)
                next_log = now + 10
    print(f"[INFO] 手册 PDF 核对完成：总计 {len(sources)}，跨批次引用 {cross_batch}，耗时 {time.monotonic()-started:.1f}s",
          flush=True)
    return sources, cross_batch


@contextmanager
def _manifest_lock(dest):
    # 锁定独立文件。替换清单时它不变，进程退出会释放锁，不删除锁文件。
    with dest.with_name(dest.name + ".lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            print("[WARNING] 恢复清单正在写入，本次未覆盖，请重新核对后重试", flush=True)
            raise BlockingIOError("恢复清单正在写入") from None
        yield


def _write_manifest_atomic(manifest, dest):
    require(dest.suffix.lower() == ".json", "恢复清单须为 JSON 文件")
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2)
    with _manifest_lock(dest):
        _replace_manifest(dest, payload)


def _replace_manifest(dest, payload):
    if dest.exists():
        old_bytes = dest.read_bytes()
        if old_bytes.decode("utf-8-sig").replace("\r\n", "\n") == payload:
            print("[INFO] 恢复清单无变化，保留原文件", flush=True)
            return
        backup = dest.with_name(
            f"{dest.stem}.before-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}{dest.suffix}"
        )
        with backup.open("xb") as stream:
            stream.write(old_bytes)
        require(backup.read_bytes() == old_bytes, "旧清单备份校验失败")
        print(f"[INFO] 已备份旧恢复清单：{backup.name}", flush=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=dest.parent,
            prefix=dest.name + ".", suffix=".part", delete=False,
        ) as stream:
            temp_path = Path(stream.name)
            stream.write(payload.encode("utf-8"))
        os.replace(temp_path, dest)
        temp_path = None
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def audit(report=True, output_path=None):
    from kb.import_process.item_services import load_item_config
    from kb.import_process.milvus_auto_import import prepare_import_chunks
    env = dotenv_values(ROOT / ".env", interpolate=False)
    settings = load_item_config(env)
    start = time.monotonic()
    rows = list(snapshot(env))
    stats = Counter(versions=len(rows))
    images, folders, documents = {}, set(), []
    referenced_keys = set()
    print(f"[INFO] 只读核对 {len(rows)} 个有效版本", flush=True)
    for index, (version, name, path) in enumerate(rows, 1):
        metadata = {}
        state = load_state(version, name, path, metadata=metadata)
        for doc in document_states(state):
            prepared = prepare_import_chunks(doc, settings)
            stats["chunks"] += len(prepared["records"])
            stats["documents"] += 1
        chunk_refs = _extract_image_keys(state)
        referenced_keys.update(chunk_refs)
        for folder in sorted({(ROOT / p).parent for p in metadata["checkpoints"]} or {path.parent.parent}):
            folders.add(folder)
            found = collect_images(folder, env["MINIO_BUCKET"])
            require(all(images.get(k, v) == v for k, v in found.items()), "同名图片哈希冲突")
            images.update(found)
        stats[path.name] += 1
        documents.append({"version":version, "backup":str(path.relative_to(ROOT)),
                          **metadata, "chunks":len(state["chunks"])})
        if index % 5 == 0 or index == len(rows):
            print(f"[INFO] 版本 {index}/{len(rows)}，已校验 {stats['chunks']} 个切片", flush=True)
    missing = referenced_keys.difference(images)
    if missing:
        output_index = _index_output_images(ROOT / "outputs", env["MINIO_BUCKET"])
        require(missing.issubset(output_index), "缺少引用图片的原始清单")
        # 目录只用于查找本地原件，不能将同目录的其他对象一并加入恢复清单。
        fallback_folders = {output_index[key][0] for key in missing}
        folders.update(fallback_folders)
        images.update((key, sha) for key, (_, sha) in output_index.items() if key in missing)
        print(f"[INFO] 从原始任务清单补齐引用图片 {len(missing)} 个，匹配目录 {len(fallback_folders)} 个",
              flush=True)
    images = {key: sha for key, sha in images.items() if key in referenced_keys}
    require(images.keys() == referenced_keys, "正文引用图片缺少清单记录")
    require(all(Path(key).stem == sha for key, sha in images.items()), "图片对象键与哈希不符")
    local = {}
    paths = sorted({p for folder in folders for p in folder.rglob("*")
                    if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp") and p.is_file()})
    for i, path in enumerate(paths, 1):
        require(path.resolve().is_relative_to(ROOT / "outputs"), "图片超出输出目录")
        local[digest(path)] = path
        if i % 1500 == 0:
            print(f"[INFO] 图片哈希 {i}/{len(paths)}", flush=True)
    require(not set(images.values()).difference(local), "缺少图片原件")
    stats["objects"] = len(images)
    stats["image_contents"] = len(set(images.values()))
    sources, cross_batch = _verify_batch_pdfs(ROOT / "outputs/manuals_batch")
    stats.update(pdf_files=len(sources), pdf_contents=len(set(sources)),
                 cross_batch_pdfs=cross_batch)
    manifest = {"counts":dict(stats), "documents":documents,
                "images":{k:{"sha256":v, "file":str(local[v].relative_to(ROOT))} for k,v in images.items()}}
    if report:
        private_root = PRIVATE.resolve()
        dest = (Path(output_path) if output_path is not None else private_root / "verified.json").resolve(strict=False)
        require(dest.is_relative_to(private_root), "输出清单超出私有恢复目录")
        _write_manifest_atomic(manifest, dest)
        print(f"[INFO] 恢复清单已就绪：{dest.name}", flush=True)
    print("[INFO] 本地核对通过", dict(stats), f"{time.monotonic()-start:.1f}s", flush=True)
    return manifest


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        audit()
    except Exception as error:
        import traceback
        print("[ERROR]", type(error).__name__, [(Path(f.filename).name,f.lineno)
               for f in traceback.extract_tb(error.__traceback__)])
        raise SystemExit(1)
