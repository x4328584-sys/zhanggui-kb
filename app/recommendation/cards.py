"""全目录规格卡的统一读取、定向原文核验与失败递补。"""
import hashlib
import json
from pathlib import Path

from workflow_logging import logger, log_step

CATALOG = Path(__file__).resolve().parents[2] / ".local" / "selection" / "catalog.json"


def fetch(pks):
    from kb.milvus_client import milvus_client
    from kb.import_process.item_services import load_item_config
    from kb.milvus_versions import VersionRegistry
    cfg = load_item_config()
    registry = VersionRegistry(cfg)
    client = milvus_client.get_client(cfg)
    with registry.search_filter() as active:
        return client.query(cfg.milvus_chunk_collection, filter=f"pk in {pks} and ({active})",
                            output_fields=["pk","item_name","file_title","source_chunk_id","metadata","content"],
                            limit=len(pks), timeout=5)


def load_cards(category=None):
    index = json.loads(CATALOG.read_text(encoding="utf8"))
    cards = index["cards"]
    if index["schema"] != 1 or len(cards) != index["catalog_size"]:
        raise ValueError("选购索引不完整")
    return [c for c in cards if c["specs"] and (not category or c["category"] == category)]


def _verify_batch(cards, read):
    ids = sorted({int(s["pk"]) for card in cards for s in card["specs"]})
    if not ids:
        return []
    hits = {h["pk"]:h for h in read(ids)}

    def verified(card, spec):
        row = hits.get(spec["pk"])
        return (row and row["item_name"]==card["name"] and row["file_title"]==spec["title"]
                and row["metadata"].get("import_version")==card["version"]
                and row["source_chunk_id"]==spec["chunk"]
                and hashlib.sha256(row["content"].encode()).hexdigest()==spec["sha256"])

    return [c for c in cards if c["specs"] and all(verified(c,s) for s in c["specs"])]


@log_step
def verified_cards(ordered, limit=None, *, read=None):
    """按本地排序分批核验。失效卡不参与推荐，沿原排序递补。"""
    cards = ordered
    size = limit or len(cards) or 1
    out = []
    examined = 0
    for start in range(0,len(cards),size):
        batch = cards[start:start+size]
        examined += len(batch)
        out.extend(_verify_batch(batch, read or fetch))
        if limit and len(out)>=limit:
            break
    logger.info("[selection.verify] 候选=%d | 核验=%d | 有效=%d", len(cards),examined,len(out))
    return out[:limit]
