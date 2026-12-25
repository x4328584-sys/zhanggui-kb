"""P29 第二批封存集。离线校验原文件及正例正文隔离，复用 P28 评分函数。"""
import json
from pathlib import Path
import re

from .catalog import active, backup, execute, fingerprint, info, manifest
from .phase28_blind import AUDIT, COUNTS, _validate, assess, normalize

SEAL = "31788426c8beb69df94f1b0bce1f3d21effb92a921d2d8da2d15575521831602"
SUITE = Path(__file__).with_suffix(".json")
__all__ = ["load_suite", "assess", "SEAL", "SUITE", "COUNTS"]


def _exclusions(dataset, names):
    """检查六份既有题集的冻结摘要，解析版本、文件与历史题目。"""
    prior = {}
    for name, expected in dataset["excluded"].items():
        data = json.loads((SUITE.parent / name).read_text(encoding="utf8"))
        if fingerprint(data) != expected:
            raise ValueError("既有基准已变化")
        prior[Path(name).name] = data
    manual = prior["cases.json"]["cases"] + prior["independent_p27.json"]["cases"]
    blind = prior["phase28_blind.json"]["cases"]
    pairs = prior["phase29_pairs.json"]["pairs"]
    qa, extra = prior["qa.evidence.json"], prior["retrieval_extra.json"]
    old = {c["version"] for c in manual + pairs} | {names[i] for c in blind for i in c["items"]}
    legacy = {qa["item_name"]} | {n for c in extra for n in c["item_names"]}
    legacy.update(e["item_name"] for c in extra for e in c["evidence"])
    excluded = old | {names[n] for n in legacy}
    history = [c["query"] for c in manual + blind]
    history += [c[key] for c in pairs for key in ("positive", "negative")]
    history += [c["question"] for c in qa["cases"] + extra]
    if (len(old), len(legacy), len(excluded), len(history)) != (54, 20, 59, 134):
        raise ValueError("历史版本范围异常")
    if not excluded <= set(names.values()) or any(
            normalize(c["query"]) in {normalize(q) for q in history} for c in dataset["cases"]):
        raise ValueError("历史清单无法匹配或题目重复")
    return excluded, {qa["source_sha256"]}


def _isolated(cases, catalog, old_sources, old_bodies):
    """新文件哈希不得重复，正例不得复用历史版本完整正文或出现多重锚点。"""
    sources, bodies = set(), set()
    for rows in catalog.values():
        hashes = {r["source_file_sha256"] for r in rows.values()}
        if len(hashes) != 1:
            raise ValueError("入选版本包含多个原文件")
        source = hashes.pop()
        if not re.fullmatch("[0-9a-f]{64}", source or "") or source in sources | old_sources:
            raise ValueError("源文件重复或摘要缺失")
        sources.add(source)
    for c in cases:
        for g in c["gold"]:
            rows = catalog[g["version"]]
            row = rows[g["pk"]]
            body = normalize(row["content"])
            if not body or body in old_bodies or body in bodies:
                raise ValueError("标准证据正文重复")
            bodies.add(body)
            terms = [normalize(t) for t in g["terms"]]
            if sum(all(t in text for t in terms) for text in (
                    normalize(r["content"]) for r in rows.values())) != 1:
                raise ValueError("版本内完整锚点不唯一")
            if c["kind"] == "table" and "<td" not in row["content"]:
                raise ValueError("表格证据异常")
    if len(bodies) != 24:
        raise ValueError("缺少标准证据")


def load_suite(audit=AUDIT):
    """与 P28 同形。返回全部生效版本、封存题、仅本次入选版本的原文映射。"""
    dataset = json.loads(SUITE.read_text(encoding="utf8"))
    stamps = json.loads((Path(audit) / "summary.json").read_text(encoding="utf8"))["manifests"]
    if fingerprint(dataset) != SEAL or fingerprint(stamps) != dataset["snapshot"]:
        raise ValueError("题集或基准清单变动")
    cases = dataset["cases"]
    before = active()
    names = {n: v for v, n, _ in before}
    if len(before) != 81 or len(names) != len(before) or set(names.values()) != set(stamps):
        raise ValueError("生效版本变化")
    excluded, sources = _exclusions(dataset, names)
    selected = {names[n] for c in cases for n in c["items"]}
    if len(selected) != 9 or excluded & selected:
        raise ValueError("版本不独立")
    catalog, bodies = {}, set()
    for version, _, path in before:
        if version not in excluded | selected:
            continue
        rows = backup(path)
        if manifest(rows) != stamps[version]:
            raise ValueError("本地备份与封存清单不符")
        if version in selected:
            catalog[version] = {d["pk"]: d for d in rows}
        else:
            sources.update(d["source_file_sha256"] for d in rows)
            bodies.update(normalize(d["content"]) for d in rows)
    _validate(cases, catalog, names)
    _isolated(cases, catalog, sources, bodies)
    return before, cases, catalog


def verify():
    info("P29 blind offline integrity check started")
    before, cases, catalog = load_suite()
    info(f"P29 blind sealed active={len(before)} old_versions=59 cases={len(cases)} "
         f"new_files={len(catalog)} evidence={sum(len(c['gold']) for c in cases)} sha256={SEAL}")


if __name__ == "__main__":
    execute(verify)
