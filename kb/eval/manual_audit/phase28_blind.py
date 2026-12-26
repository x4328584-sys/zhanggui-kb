"""P28 离线封存集与确定性评分。试题、标准来源、回答正文不写入日志。"""
from collections import Counter
from html import unescape
import json
from pathlib import Path
import re
import unicodedata

from .catalog import ROOT, active, backup, execute, fingerprint, info, manifest

SEAL = "204dbf0009111f4c13bce4cef03073f44f98bdd4d4ad60b69c7deae7644bffb2"
AUDIT = ROOT / "outputs/retrieval_eval/chunk_audit_20261215"
SUITE = Path(__file__).with_suffix(".json")
COUNTS = {"table": 4, "steps": 6, "heading": 4, "pair": 2, "missing": 4}
GAP = re.compile(r"未.{0,11}(?:提|给|说|标|知|明|记|列|载|披露|提供|找到|查到|查阅|涉及)|没有|无法|不足|不确定|不能确定|缺少|没提供|没写|无相关|无从|不包含|不存在")
REF = re.compile(r"\[(\d+)\]")
MAX_REFERENCE_DIGITS = 6


def reference_numbers(answer):
    """从已归一化的回答中分离编号与超长角标，避免将任意长字符串转成整数。"""
    numbers, oversized = set(), set()
    for match in REF.finditer(answer):
        digits = match[1]
        if len(digits) > MAX_REFERENCE_DIGITS:
            oversized.add(digits)
        else:
            numbers.add(int(digits))
    return numbers, len(oversized)


def normalize(value):
    text = re.sub(r"</?[a-zA-Z][^>]*>|!\[.*?\]\(.*?\)", "", unescape(value))
    return re.sub(r"[\s*]+", "", unicodedata.normalize("NFKC", text).lower())


def _validate(cases, catalog, by_name):
    if Counter(c["kind"] for c in cases) != COUNTS or len({c["id"] for c in cases}) != 20:
        raise ValueError("题集分组或编号异常")
    if len({normalize(c["query"]) for c in cases}) != len(cases):
        raise ValueError("题目重复")
    for c in cases:
        items = set(c["items"])
        if len(items) != (2 if c["kind"] == "pair" else 1) or any(
                n not in by_name or n not in c["query"] for n in items):
            raise ValueError("标准型号缺失")
        if c["kind"] == "missing":
            if c["gold"] or c["checks"]:
                raise ValueError("无答案题附带正例证据")
            re.compile(c["forbidden"])
            source = catalog[by_name[c["items"][0]]]
            if any(re.search(c["absent"], normalize(d["content"])) for d in source.values()):
                raise ValueError("负例排除词命中正文")
            continue
        if not c["checks"] or {g["item"] for g in c["gold"]} != items:
            raise ValueError("正例缺少依据或答案锚点")
        for pattern in c["checks"]:
            re.compile(pattern)
        if c["kind"] == "steps" and len({g["pk"] for g in c["gold"]}) < 2:
            raise ValueError("步骤题未跨片")
        for g in c["gold"]:
            d = catalog[g["version"]][g["pk"]]
            if (d["item_name"] != g["item"] or d["import_version"] != g["version"]
                    or d["source_chunk_id"] != g["chunk"] or d["index"] != g["index"]
                    or not g["terms"] or not all(normalize(t) in normalize(d["content"]) for t in g["terms"])):
                raise ValueError("证据锚点失配")


def load_suite(audit=AUDIT):
    """返回本地生效清单、带品名的原题、版本到原文主键的映射。仅离线读取。"""
    dataset = json.loads(SUITE.read_text(encoding="utf8"))
    stamps = json.loads((Path(audit)/"summary.json").read_text(encoding="utf8"))["manifests"]
    if fingerprint(dataset) != SEAL or fingerprint(stamps) != dataset["snapshot"]:
        raise ValueError("题集或基准手册摘要改变")
    cases = dataset["cases"]
    before = active()
    names = {n:v for v,n,_ in before}
    if (len(before) != len(names) or len(before) != len(stamps)
            or {v for v,_,_ in before} != set(stamps)):
        raise ValueError("生效手册已变化")
    prior = {c["version"] for filename in ("cases.json", "independent_p27.json")
             for c in json.loads(SUITE.with_name(filename).read_text(encoding="utf8"))["cases"]}
    selected = {names[item] for c in cases for item in c["items"]}
    if len(selected) != 12 or prior & selected or len(prior) != 32 or not prior <= stamps.keys():
        raise ValueError("版本覆盖范围异常")
    catalog, old_sources, new_sources = {}, set(), set()
    for v, _, path in before:
        if v not in selected | prior:
            continue
        rows = backup(path)
        if manifest(rows) != stamps[v]:
            raise ValueError("本机备份与生效版本摘要失配")
        sources = {c["source_file_sha256"] for c in rows}
        if v in selected:
            new_sources.update(sources)
            catalog[v] = {d["pk"]: d for d in rows}
        else:
            old_sources.update(sources)
    if (not all(new_sources) or new_sources & old_sources):
        raise ValueError("原文件不独立")
    _validate(cases,catalog,names)
    return before, cases, catalog


def _original(doc, catalog):
    origin = catalog.get(doc.get("import_version"), {}).get(doc.get("pk"))
    return bool(origin and doc.get("source_chunk_id") == origin["source_chunk_id"]
                and doc.get("item_name") == origin["item_name"]
                and isinstance(doc.get("text"), str) and doc["text"].strip()
                and origin["content"].strip().startswith(doc["text"].strip()))


def assess(case, result, catalog):
    """只返回布尔值和计数。角标按本轮证据顺序解释，不混入客户记忆编号。"""
    docs = result.get("context_chunks") or []
    answer = unicodedata.normalize("NFKC", result.get("answer") or "")
    body = normalize(REF.sub("",answer))
    targets = set(case["items"])
    chosen = set(result.get("item_names") or [])
    seen = {d.get("item_name") for d in docs}
    wrong = bool((chosen|seen) - targets)
    selected = chosen == targets
    asked = (result.get("answer_status") == "needs_clarification"
             or result.get("intent_status") == "needs_clarification")
    markers, oversized = reference_numbers(answer)
    invalid = oversized > 0 or any(i < 1 or i > len(docs) for i in markers)
    authentic = all(_original(d,catalog) for d in docs)
    out = dict(wrong=wrong, selected=selected, asked=asked, invalid_marker=invalid,
               valid_numbers=bool(markers) and not invalid, count=len(markers) + oversized,
               source_valid=authentic, gap=bool(GAP.search(body)))
    if not case["gold"]:
        for item in targets:
            body = body.replace(normalize(item), "")
        # 排除型号尾部数字加字母 H 被误当成小时数。
        body = re.sub(r"[a-z][0-9]+[-‐‑–][0-9]+h", "", body)
        value = bool(re.search(case["forbidden"],body))
        out.update(forbidden_value=value, gap_without_value=bool(
            out["gap"] and not value and not asked and selected and not wrong and not invalid
            and authentic and result.get("answer_status") in ("generated","insufficient_evidence")))
        return out
    needed = []
    for g in case["gold"]:
        hit = {i for i,d in enumerate(docs,1) if d.get("pk") == g["pk"]
               and d.get("import_version") == g["version"] and _original(d,catalog)
               and all(normalize(t) in normalize(d["text"]) for t in g["terms"])}
        needed.append(hit)
    complete = bool(all(needed) and not wrong and authentic)
    phrases = all(re.search(pattern,body) for pattern in case["checks"])
    sources = complete and not invalid and all(bool(hit & markers) for hit in needed)
    out.update(complete=complete, key_phrases=phrases, all_sources_cited=sources,
               strict=bool(phrases and sources and selected and not asked
                           and result.get("answer_status") == "generated"))
    return out


def verify():
    info("P28 blind offline integrity check started")
    before,cases,catalog = load_suite()
    info(f"P28 blind verified cases={len(cases)} active={len(before)} "
         f"versions={len(catalog)} evidence={sum(len(c['gold']) for c in cases)} "
         f"sha256={SEAL}")


if __name__ == "__main__":
    execute(verify)
