"""Read-only, version-specific access and repeatable fingerprints for manual experiments."""
from hashlib import sha256
import json
import logging
from pathlib import Path
from time import monotonic
import traceback

from deploy.recovery.catalog import ROOT, dotenv_values, read, snapshot

START = monotonic()
KEYS = ("index", "section_index", "heading_path", "oversized", "batch_document_key",
        "source_file_sha256", "parent_source_chunk_id", "repair_part_index", "repair_part_count")


def info(event):
    print(f"[INFO] {event} elapsed_s={monotonic()-START:.1f}", flush=True)


def execute(main):
    logging.disable(logging.CRITICAL)
    try:
        main()
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"[ERROR] {type(exc).__name__} {Path(frame.filename).name}:{frame.lineno}", flush=True)
        raise SystemExit(1) from None


def fingerprint(obj):
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return sha256(data.encode("utf-8")).hexdigest()


def active():
    env = dotenv_values(ROOT / ".env", interpolate=False)
    return sorted(snapshot(env), key=lambda row: row[1])


def source_key(c):
    return (c["import_version"], c["item_name"], c["item_document_id"],
            c.get("batch_document_key") or c.get("source_file_sha256") or c["file_title"])


def ref(c):
    return (*source_key(c), c["index"])


def thin(c):
    return {k: c.get(k) for k in ("pk", "content", "source_chunk_id", "import_version",
                                 "item_name", "item_document_id", "file_title", *KEYS)}


def backup(path):
    return [thin(c) for c in read(path)["chunks"]]


def fetch(client, collection, version, name, expected):
    from kb.milvus_versions import version_filter
    fields = ["pk", "file_title", "item_name", "document_id", "source_chunk_id", "metadata", "content"]
    if not expected or len(expected) >= 16383:
        raise ValueError("unsupported manual size")
    rows = client.query(collection, filter=version_filter(name, version), output_fields=fields,
                        limit=len(expected)+1, timeout=45, consistency_level="Strong")
    if len(rows) != len(expected):
        raise ValueError("active count differs")
    known = {c["pk"]: c for c in expected}
    found = []
    for row in rows:
        c = thin({**row["metadata"], **row, "item_document_id": row["document_id"]})
        local = known.pop(c["pk"])
        if c["import_version"] != version or c["item_name"] != name:
            raise ValueError("unexpected active item or version")
        if c != local:
            raise ValueError("active manifest differs: " + ",".join(k for k in c if c[k] != local[k]))
        found.append(c)
    return sorted(found, key=ref)


def manifest(cs):
    if len(set(map(ref, cs))) != len(cs):
        raise ValueError("duplicate source index")
    return fingerprint(sorted(cs, key=ref))


def scan():
    from kb.import_process.item_services import load_item_config
    from kb.milvus_client import milvus_client
    cfg = load_item_config(dotenv_values(ROOT / ".env", interpolate=False))
    rows = active()
    info(f"active versions={len(rows)}")
    client = milvus_client.get_client(cfg)
    try:
        for idx, (v, name, path) in enumerate(rows):
            cs = fetch(client, cfg.milvus_chunk_collection, v, name, backup(path))
            yield idx, cs, manifest(cs)
        if active() != rows:
            raise RuntimeError("active versions changed")
    finally:
        milvus_client.close()
