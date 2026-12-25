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


def load_state(version, name, path):
    data = read(path)
    if path.name == "union.json":
        state = read(path.parent.parent / "checkpoint.json")["state"]
        require(data["import_version"] == version and
                len(data["chunks"]) == len(data["records"]), "合并备份版本不一致")
        require(all(r["metadata"]["import_version"] == version and r["content"]==c["content"] and
                    r["source_chunk_id"]==c["source_chunk_id"] and r["document_id"]==state["item_document_id"]
                    for r,c in zip(data["records"],data["chunks"],strict=True)), "合并记录与切片不一致")
        state["chunks"] = data["chunks"]
    else:
        state = data
        require(data["milvus_import_version"] == version, "单文件备份版本不一致")
    require(state["item_name"] == name and len(state["item_dense_vector"]) == 1024
            and state["item_sparse_vector"], "主体向量缺失")
    require(state["chunks"] and all(c.get("import_version") == version and
            c["item_name"] == name and c["item_document_id"] == state["item_document_id"]
            for c in state["chunks"]), "切片归属不一致")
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
        state = load_state(version, name, path)
        prepared = prepare_import_chunks(state, settings)
        folder = path.parent.parent
        folders.add(folder)
        found = collect_images(folder, env["MINIO_BUCKET"])
        require(all(images.get(k, v) == v for k, v in found.items()), "同名图片哈希冲突")
        images.update(found)
        stats["chunks"] += len(prepared["records"])
        stats[path.name] += 1
        documents.append({"version":version, "backup":str(path.relative_to(ROOT)),
                          "sha256":digest(path), "chunks":len(state["chunks"])})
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
