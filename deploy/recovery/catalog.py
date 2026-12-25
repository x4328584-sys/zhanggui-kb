"""掌柜智库发布备份核对。默认只读原版本库，绝不请求之前的 IP。"""
from collections import Counter
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import sys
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


def collect_images(folder, bucket):
    images = {}
    manifests = list(folder.rglob("*.images.json"))
    if not manifests:
        return images
    for manifest in manifests:
        data = read(manifest)
        require(data["bucket"] == bucket and data["status"] == "completed", "图片清单不完整")
        for result in data["results"]:
            key = result["object_name"]
            require(key.startswith("zhanggui-images/") and ".." not in key.split("/")
                    and "?" not in key and "\\" not in key, "对象键不合法")
            images[key] = result["sha256"]
    return images


def audit(report=True):
    from kb.import_process.item_services import load_item_config
    from kb.import_process.milvus_auto_import import prepare_import_chunks
    env = dotenv_values(ROOT / ".env", interpolate=False)
    settings = load_item_config(env)
    start = time.monotonic()
    rows = list(snapshot(env))
    stats = Counter(versions=len(rows))
    images, folders, documents = {}, set(), []
    print(f"[INFO] 只读核对 {len(rows)} 个有效版本", flush=True)
    for index, (version, name, path) in enumerate(rows, 1):
        metadata = {}
        state = load_state(version, name, path, metadata=metadata)
        for doc in document_states(state):
            prepared = prepare_import_chunks(doc, settings)
            stats["chunks"] += len(prepared["records"])
            stats["documents"] += 1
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
    sources = []
    for p in (ROOT/"outputs/manuals_batch").glob("*/manifest.json"):
        for entry in read(p)["files"]:
            source = Path(entry["source_path"]).resolve(strict=True)
            require(source.is_relative_to(p.parent) and digest(source) == entry["sha256"], "原始手册哈希错误")
            sources.append(entry["sha256"])
    stats.update(pdf_files=len(sources), pdf_contents=len(set(sources)))
    manifest = {"counts":dict(stats), "documents":documents,
                "images":{k:{"sha256":v, "file":str(local[v].relative_to(ROOT))} for k,v in images.items()}}
    if report:
        PRIVATE.mkdir(parents=True, exist_ok=True)
        dest = PRIVATE/"verified.json"
        temp = dest.with_suffix(".part")
        temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(dest)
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
