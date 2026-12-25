"""只在原始证据选定之后补同节上下文。每条邻片使用自己的 Milvus 主键和引用。"""
from collections import defaultdict
from pathlib import Path
import re
import time
import traceback
import unicodedata

from workflow_logging import logger

STEP = re.compile(r"^\s*(?:[-*+>]\s+)?(?:\*\*)?(?:"
                  r"步骤\s*(?P<label>\d{1,2})(?!\d)|第\s*(?P<ord>\d{1,2})\s*步|"
                  r"\((?P<bracket>\d{1,2})\)|(?P<num>\d{1,2})[.、)](?!\d)|"
                  r"(?P<bare>\d{1,2})\s+(?=[\u4e00-\u9fff]))")
ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr\s*>", re.I | re.S)
TABLE = re.compile(r"<table\b[^>]*>.*?</table\s*>", re.I | re.S)
IMAGE = re.compile(r"!\[.*?\]\([^\n]*?\)|<img\b[^>]*>", re.I)


def project_metadata(data):
    """只接受原始库字段，不透传完整解析元数据。"""
    info = {}
    for k in ("index", "section_index", "repair_part_index", "repair_part_count"):
        if type(data.get(k)) is int and 0 <= data[k] < 2**31:
            info[k] = data[k]
    for k in ("item_document_id", "batch_document_key", "source_file_sha256", "parent_source_chunk_id"):
        if isinstance(data.get(k), str) and data[k].strip() and len(data[k]) <= 256:
            info[k] = data[k]
    path = data.get("heading_path")
    if isinstance(path, list):
        titles = []
        for entry in path[-8:]:
            title = entry.get("title") if isinstance(entry, dict) else None
            if isinstance(title, str) and title.strip() and len(title) <= 256 and "://" not in title:
                titles.append(" ".join(title.split()))
        if titles:
            info["headings"] = titles
    return info


def _steps(text):
    body = unicodedata.normalize("NFKC", TABLE.sub("", IMAGE.sub("", text)))
    return [(m.lastgroup, int(m[m.lastgroup])) for line in body.splitlines()
            if "|" not in line and "<td" not in line and (m := STEP.match(line)) and int(m[m.lastgroup])]


def _join(left, right):
    a, b = left["metadata"], right["metadata"]
    if a.get("parent_source_chunk_id") or b.get("parent_source_chunk_id"):
        i, j = a.get("repair_part_index", 0), b.get("repair_part_index", 0)
        return (a.get("parent_source_chunk_id") == b.get("parent_source_chunk_id")
                and 0 < i == j-1 and j <= a.get("repair_part_count", 0)
                and a.get("repair_part_count") == b.get("repair_part_count"))
    x, y = left["text"], right["text"]
    if re.search(r"</table>\s*$", x, re.I) and re.match(r"\s*(?:续表\s*)?<table\b", y, re.I):
        before, after = ROW.findall(x), ROW.findall(y)
        if before and after and not re.search(r"<th\b", y, re.I):
            cols = len(re.findall(r"<t[hd]\b", before[-1], re.I))
            return cols >= 2 and cols == len(re.findall(r"<t[hd]\b", after[0], re.I))
        return False
    prev, nxt = _steps(x), _steps(y)
    return bool(prev and nxt and prev[-1][0] == nxt[0][0] and prev[-1][1]+1 == nxt[0][1])


def _key(doc):
    m = doc.get("metadata") or {}
    if (doc.get("source_type") != "milvus" or type(doc.get("pk")) is not int or
            not isinstance(m, dict) or not m.get("item_document_id") or
            type(m.get("section_index")) is not int or type(m.get("index")) is not int or
            not doc.get("item_name") or not doc.get("collection_name") or
            not re.fullmatch("[0-9a-f]{32}", doc.get("import_version") or "")):
        return None
    return (doc["collection_name"], doc["item_name"], doc["import_version"], m["item_document_id"],
            m.get("batch_document_key"), m.get("source_file_sha256"), doc["file_title"], m["section_index"])


def _can_expand(doc):
    m, text = doc["metadata"], doc["text"]
    if doc.get("context_truncated") or any(re.sub(r"\s+", "", h) in ("目录","索引","插图目录","表格目录")
                                           for h in m.get("headings", [])):
        return False
    return bool(m.get("parent_source_chunk_id") or _steps(text) or
                re.search(r"</table>\s*$|^\s*(?:续表\s*)?<table\b", text, re.I))


def _fetch(wanted):
    """最多一次只读 RPC。按原生效版本和文档精确限定，不进行向量检索。"""
    from kb.import_process.item_services import load_item_config
    from kb.milvus_client import milvus_client, _sdk_operation
    from kb.milvus_filters import escape_milvus_string
    from kb.milvus_versions import current_versions_readonly, version_filter
    cfg = load_item_config()
    client = milvus_client.get_client(cfg)
    clauses = []
    collection = cfg.milvus_chunk_collection
    with current_versions_readonly(cfg) as active:
        for key, indices in wanted.items():
            coll, name, version, doc_id, batch, sha, _, section = key
            if coll != collection or active.get(name) != version:
                continue
            parts = [version_filter(name, version), "document_id == "+escape_milvus_string(doc_id),
                     f'metadata["section_index"] == {section}', f'metadata["index"] in {sorted(indices)}']
            for field, value in (("batch_document_key",batch), ("source_file_sha256",sha)):
                if value:
                    parts.append(f'metadata["{field}"] == '+escape_milvus_string(value))
            clauses.append("("+" and ".join(parts)+")")
        if not clauses:
            return []
        with _sdk_operation("manual_neighbors"):
            rows = client.query(collection, filter=" or ".join(clauses), consistency_level="Strong",
                output_fields=["pk","document_id","item_name","source_chunk_id","file_title","content","metadata"],
                limit=21, timeout=min(2, cfg.timeout))
    if len(rows) > 20:
        raise ValueError("ambiguous neighbor range")
    docs = []
    for row in rows:
        m = row["metadata"]
        if (row["document_id"] != m.get("item_document_id") or not row["content"].strip()
                or not row.get("source_chunk_id")):
            continue
        pk = row["pk"]
        docs.append(dict(pk=pk, doc_id=pk, chunk_id=pk, collection_name=collection,
            item_name=row["item_name"], file_title=row["file_title"], title=row["file_title"].strip()[:512],
            source="local", source_type="milvus", import_version=m.get("import_version"),
            source_chunk_id=row["source_chunk_id"], evidence_id=f"milvus:{collection}:{pk}",
            metadata=project_metadata(m), context_truncated=False,
            text=row["content"].strip(), content=row["content"].strip()))
    return docs


def expand_documents(docs, budget, single):
    """沿原命中直接补一跳，先保留原文、编号及子题归属，再使用剩余预算。"""
    started = time.monotonic()
    out = [dict(doc) for doc in docs]
    remain = budget - sum(len(d["text"]) for d in docs)
    seen = {d["evidence_id"] for d in docs}
    wanted = defaultdict(set)
    seeds = []
    for doc in docs:
        key = _key(doc)
        if key and len(out)<10 and remain>0 and _can_expand(doc):
            idx = doc["metadata"]["index"]
            wanted[key].update(i for i in (idx-1, idx+1) if i>=0)
            seeds.append((doc, key, idx))
    neighbors = {}
    if wanted:
        from app.query_process.manual_metrics import current
        meter = current.get()
        fetch_start = time.monotonic()
        try:
            for n in _fetch(wanted):
                key = _key(n)
                if key not in wanted or n["metadata"]["index"] not in wanted[key]:
                    continue
                k = (key, n["metadata"]["index"])
                neighbors[k] = None if k in neighbors else n
        except Exception as error:
            frame = traceback.extract_tb(error.__traceback__)[-1]
            logger.warning("[manual_context] 略过邻片 | 类型=%s | 位置=%s:%d",
                           type(error).__name__, Path(frame.filename).name, frame.lineno)
            neighbors.clear()
            if meter:
                meter.values["neighbor_error"] = True
        finally:
            if meter:
                meter.values["neighbor_ms"] = round(1000*(time.monotonic()-fetch_start),2)
    for seed, key, i in seeds:
        for delta in (-1, 1):
            n = neighbors.get((key, i+delta))
            if (not n or n["evidence_id"] in seen or len(out)>=10 or
                    len(n["text"]) > min(single, remain)):
                continue
            if not (_join(n, seed) if delta<0 else _join(seed, n)):
                continue
            neighbor = dict(n, neighbor_of=seed["evidence_id"])
            if "covered_subquery_ids" in seed:
                neighbor["covered_subquery_ids"] = list(seed["covered_subquery_ids"])
                neighbor["subquery_scores"] = {}
            seen.add(n["evidence_id"])
            out.append(neighbor)
            remain -= len(n["text"])
    titles = 0
    for doc in out:
        if doc.get("source_type") != "milvus":
            continue
        headings = (doc.get("metadata") or {}).get("headings", [])
        if not headings or headings[-1] in doc["text"]:
            continue
        label = " > ".join(headings)
        if len(label) <= min(512, remain, single-len(doc["text"])):
            doc["section_path"] = label
            remain -= len(label)
            titles += 1
    logger.info("[manual_context] 原始=%d | 查询组=%d | 补片=%d | 标题=%d | 耗时=%.3fs",
                len(docs), len(wanted), len(out)-len(docs), titles, time.monotonic()-started)
    return out
