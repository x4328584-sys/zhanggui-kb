"""只读载入检索标注，以商品和来源切片编号核对当前生效版本。"""
import csv
from hashlib import sha256
import json
from pathlib import Path
import re

from kb.milvus_filters import build_milvus_string_in_filter

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).resolve().parent / "eval_doc"


def require(ok, error):
    if not ok:
        raise ValueError(error)


def digest(data):
    return sha256(data).hexdigest()


def source_key(row):
    pair = row.get("item_name"), row.get("source_chunk_id")
    require(all(isinstance(x, str) and x.strip() for x in pair), "切片标识无效")
    return pair


def original_cases(folder=DATA, root=ROOT):
    """旧评测集只读取原始位置与备份，不把旧 Milvus 主键用作相关性标识。"""
    with (folder / "qa.csv").open(encoding="utf-8-sig", newline="") as stream:
        records = list(csv.DictReader(stream))
    label = json.loads((folder / "qa.evidence.json").read_text(encoding="utf-8-sig"))
    def artifact(name):
        path = (root / label[name]).resolve(strict=True)
        require(path.is_relative_to(root.resolve()), "原始材料路径越界")
        return path.read_bytes()
    src = artifact("source_path")
    require(digest(src) == label["source_sha256"], "原手册摘要变化")
    lines = src.decode("utf-8-sig").splitlines()
    chunks = json.loads(artifact("chunk_backup").decode("utf-8-sig"))["chunks"]
    require(len(chunks) == label["readback_count"], "原切片数量变化")
    result = []
    for i, (rec, ann) in enumerate(zip(records, label["cases"], strict=True), 1):
        text = rec["question"]
        require(i == ann["row"] and text == ann["question"] and
                digest((text + "\n" + rec["answer"]).encode()) == ann["qa_sha256"],
                f"原题 {i} 内容或顺序变化")
        refs = []
        for ref in ann["evidence"]:
            pos, line, quote = ref["chunk_index"], ref["line"], ref["quote"]
            require(0 <= pos < len(chunks) and 1 <= line <= len(lines)
                    and quote in lines[line-1] and quote in chunks[pos]["content"]
                    and chunks[pos]["item_name"] == label["item_name"], f"原题 {i} 引文错位")
            refs.append({"item_name": label["item_name"], "source_chunk_id": chunks[pos]["source_chunk_id"],
                         "quote": quote})
        result.append({"id": f"M{i:02}", "split": "dev", "group": "原显示器", "question": text,
                       "item_names": [label["item_name"]], "evidence": refs})
    return result


def validate_cases(cases):
    seen, texts, split_items = set(), set(), {"dev": set(), "holdout": set()}
    for case in cases:
        code, q, scope = case["id"], case["question"].strip(), case["item_names"]
        require(re.fullmatch(r"[A-Z][0-9]{2}", code) and code not in seen and q and q not in texts,
                "题号或问题重复、缺失")
        seen.add(code)
        texts.add(q)
        require(case["split"] in split_items and case["group"].strip(), f"{code} 分组错误")
        require(isinstance(scope, list) and len(set(scope)) == len(scope)
                and all(isinstance(n, str) and n.strip() for n in scope), f"{code} 商品范围错误")
        refs = case["evidence"]
        require(isinstance(refs, list) and bool(refs) != bool(case.get("absent_fact", "").strip()),
                f"{code} 须标注证据或缺失事实")
        require(refs or scope, f"{code} 无答案题须限定手册")
        targets = set()
        for e in refs:
            item, _ = source_key(e)
            require((not scope or item in scope) and e["quote"].strip(), f"{code} 引文或范围错误")
            targets.add(item)
        if case["group"] == "跨型号":
            require(len(targets) > 1 and targets == set(scope), f"{code} 对比证据缺失")
        split_items[case["split"]].update(targets | set(scope))
    require(not split_items["dev"].intersection(split_items["holdout"]), "调参与留出集的目标商品重叠")


def load_cases(split="dev"):
    require(split in ("all", "dev", "holdout"), "未知数据分组")
    cases = original_cases() + json.loads((DATA / "retrieval_extra.json").read_text(encoding="utf-8"))
    validate_cases(cases)
    selected = [c for c in cases if split == "all" or c["split"] == split]
    require(selected, "分组为空")
    return selected


def match_evidence(cases, rows):
    """同一切片含多条引文时逐条检查，统计命中时只计一次。"""
    expected = {source_key(e) for c in cases for e in c["evidence"]}
    by_key = {}
    for row in rows:
        key = source_key(row)
        if key in expected:
            require(key not in by_key, "生效范围内来源编号冲突")
            by_key[key] = row["content"]
    for case in cases:
        for e in case["evidence"]:
            require(e["quote"] in by_key.get(source_key(e), ""), f"{case['id']} 引文缺失或错位")
    return len(by_key)


def snapshot(registry):
    with registry.transaction() as db:
        pairs = db.execute("SELECT item,version FROM active WHERE scope=? ORDER BY item",
                           (registry.scope,)).fetchall()
    require(pairs, "生效注册表为空")
    return dict(pairs)


def verify_active(cases, registry, client):
    versions = snapshot(registry)
    targets = {i for c in cases for i in c["item_names"]}
    refs = [e for c in cases for e in c["evidence"]]
    targets.update(e["item_name"] for e in refs)
    require(targets <= set(versions), "题目涉及的商品不在生效集合内")
    settings = registry.settings
    def query(condition, fields, limit):
        with registry.search_filter() as active:
            return client.query(settings.milvus_chunk_collection, filter=f"({active}) and ({condition})",
                                output_fields=fields, limit=limit, consistency_level="Strong",
                                timeout=settings.timeout)
    ids = sorted({e["source_chunk_id"] for e in refs})
    rows = []
    for start in range(0, len(ids), 32):
        cond = build_milvus_string_in_filter("source_chunk_id", ids[start:start+32])
        batch = query(cond, ["item_name", "source_chunk_id", "content"], 1024)
        require(len(batch) < 1024, "引文映射查询可能截断")
        rows.extend(batch)
    matched = match_evidence(cases, rows)
    for case in cases:
        if not case["evidence"]:
            cond = build_milvus_string_in_filter("item_name", case["item_names"])
            require(query(cond, ["pk"], 1), f"{case['id']} 无答案题的对照手册为空")
    require(snapshot(registry) == versions, "核验期间生效版本变化")
    return versions, {"quotes": len(refs), "unique_chunks": matched, "target_products": len(targets)}
