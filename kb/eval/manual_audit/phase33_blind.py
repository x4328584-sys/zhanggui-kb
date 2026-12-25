"""P33 独立手册题。只读核对已冻结数据，命令行只打印汇总。"""
import ast
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

from .catalog import ROOT, active, backup, execute, fingerprint, info, manifest
from .phase28_blind import AUDIT, REF, normalize


OUT = ROOT / "outputs/retrieval_eval/p33_blind"
SUITE = OUT / ".sealed/cases.json"
LOCK = OUT / "manifest.json"
SEAL = "cf57c4e4574c97e66b10f1b4d52620aebaa300b8dbf6df09293b8bbd55446dcb"
COUNTS = dict.fromkeys(("table", "steps", "heading", "figure", "pair",
                        "missing", "followup"), 4)
HERE = Path(__file__).resolve().parent
LEGACY = (
    OUT.parent / "phase25_20261214/dev_v2.json",
    OUT.parent / "phase25_20261214/.sealed/holdout_v2.json",
    OUT.parent / "phase26_fresh_v3/.sealed/cases.json",
)
MANUAL = tuple(HERE / (stem + ".json") for stem in (
    "cases", "independent_p27", "phase28_blind", "phase29_blind", "phase30_independent"))
EQUIV, PAIRS = HERE / "phase29_equiv.json", HERE / "phase29_pairs.json"
PAST_PY = tuple(HERE.parent / "phase26" / name for name in ("customer_cases.py", "pair_cases.py"))
OTHERS = (
    HERE / "phase31_regression.py",
    *(HERE / f"phase32_{part}.py" for part in (
        "answer", "citation_probe", "conversation", "fixed", "integration",
        "live", "original", "timing", "trace")),
    ROOT / "tests/check_p31_scope.py",
    *(ROOT / f"tests/check_p32_{part}.py" for part in (
        "answer", "dialogue", "preview", "profiles", "retrieval")),
)
PRIOR = (*LEGACY, *MANUAL, EQUIV, PAIRS, *PAST_PY, *OTHERS)


def _require(ok):
    if not ok:
        raise ValueError("blind fixture integrity failure")


def _read(path):
    return json.loads(path.read_text(encoding="utf8"))


def _digest(path):
    return sha256(path.read_bytes()).hexdigest()


def _history_digest():
    return {p.relative_to(ROOT).as_posix(): _digest(p) for p in PRIOR}


def _norm(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


def _grams(text, length):
    return {text[i:i + length] for i in range(max(1, len(text) - length + 1))}


def _overlaps(seen, text, width, percent):
    """字符 n-gram 的 Dice 系数，比较历史清单与新增样本。"""
    current = _grams(text, width)
    for previous in seen:
        if 200 * len(previous & current) >= percent * (len(previous) + len(current)):
            return True
    return False


def _history(catalog, by_name):
    """历史原题及标准证据，覆盖旧盲测、配对、等价项和对话基准。"""
    from kb.eval.phase26 import customer_cases, pair_cases
    questions, targets = set(), set()
    indexes = {}
    by_chunk = defaultdict(set)
    for version, docs in catalog.items():
        for d in docs.values():
            by_chunk[d["item_name"], d["source_chunk_id"]].add(d["pk"])
            indexes[version, d["index"]] = d["pk"]

    for path in LEGACY:
        for case in _read(path):
            questions.add(case["question"])
            for e in case["evidence"]:
                matched = by_chunk.get((e["item_name"], e["source_chunk_id"]))
                _require(matched)
                targets.update(matched)

    original = {}
    for path in MANUAL:
        for case in _read(path)["cases"]:
            questions.add(case["query"])
            if "version" in case:
                original[case["id"]] = case["version"]
            for g in case.get("gold", []):
                v = g.get("version") or case["version"]
                pk = indexes[v, g.get("index", g.get("idx"))]
                _require(catalog[v][pk]["source_chunk_id"] == g["chunk"])
                targets.add(pk)
    for tag, entries in _read(EQUIV)["decisions"].items():
        v = original[tag.split("/")[0]]
        for entry in entries:
            for idx in entry.get("any_of", []):
                targets.add(indexes[v, idx])
    for case in _read(PAIRS)["pairs"]:
        questions.update((case["positive"], case["negative"]))
        targets.update(g["pk"] for g in case["refs"])

    for module, cases in ((customer_cases, (*customer_cases.CASES, *customer_cases.VALIDATION)),
                          (pair_cases, pair_cases.PAIRS)):
        questions.update(c.question for c in cases)
        spacing = re.compile(r"\s+" if module is customer_cases else r"[\s*|]")
        for name, quote in module.REF.values():
            matches = {pk for pk, doc in catalog[by_name[name]].items()
                       if quote in spacing.sub("", doc["content"])}
            _require(len(matches) == 1)
            targets.update(matches)

    # 补充检查 P31/P32 中硬编码的问句，避免调用它们的主图或模型。
    for path in OTHERS:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if 6 <= len(node.value) <= 140 and "？" in node.value:
                    questions.add(node.value)
    return {_norm(q) for q in questions}, targets


def _check_reference(g, rows, historic, used, bodies):
    doc = rows[g["pk"]]
    _require(doc["source_chunk_id"] == g["chunk"] and doc["item_name"] == g["item"]
             and doc["index"] == g["index"] and doc["import_version"] == g["version"])
    _require(doc["pk"] not in historic and doc["pk"] not in used)
    used.add(doc["pk"])
    body = normalize(doc["content"])
    condensed = _norm(body)
    _require(condensed and not _overlaps(bodies, condensed, 5, 85))
    bodies.append(_grams(condensed, 5))
    terms = [normalize(t) for t in g["terms"]]
    _require(len(set(terms)) >= 2 and all(t and t in body for t in terms))
    _require(sum(all(t in value for t in terms) for value in (
        normalize(row["content"]) for row in rows.values())) == 1)
    return doc


def _check_cases(cases, catalog, by_name):
    _require(Counter(c["kind"] for c in cases) == COUNTS
             and [c["id"] for c in cases] == [f"X{i:02}" for i in range(1, len(cases) + 1)])
    prior, historic = _history(catalog, by_name)
    all_rows = {pk: row for docs in catalog.values() for pk, row in docs.items()}
    _require(len(all_rows) == sum(map(len, catalog.values())) and historic <= all_rows.keys())
    questions = [_grams(q, 3) for q in prior]
    bodies = [_grams(_norm(normalize(all_rows[pk]["content"])), 5) for pk in historic]
    source_ids = {all_rows[pk]["source_chunk_id"] for pk in historic}
    used, products = set(), set()

    for c in cases:
        items, gold, kind = c["items"], c["gold"], c["kind"]
        products.update(items)
        _require(len(items) == len(set(items)) == (2 if kind == "pair" else 1))
        _require(len(c["setup"]) == len(c.get("setup_gold", [])) == int(kind == "followup"))
        _require(c["style"] in ("spoken", "direct"))
        for q in [*c["setup"], c["query"]]:
            norm = _norm(q)
            _require(len(norm) >= 8 and norm not in prior and not _overlaps(questions, norm, 3, 70))
            questions.append(_grams(norm, 3))
        for ref in [*gold, *c.get("setup_gold", [])]:
            doc = _check_reference(ref, catalog[ref["version"]], historic, used, bodies)
            _require(doc["source_chunk_id"] not in source_ids)
            source_ids.add(doc["source_chunk_id"])
            if kind == "figure":
                _require("![" in doc["content"] or "<img" in doc["content"])
            if kind == "table":
                _require("<table" in doc["content"])
        if kind == "followup":
            _require(items[0] in c["setup"][0] and items[0] not in c["query"]
                     and c["setup_gold"][0]["item"] == items[0])
        if kind == "missing":
            _require(not gold and not c["checks"] and c["forbidden"] and c["absent"])
            _require(not re.search(c["forbidden"], ""))
            rows = catalog[by_name[items[0]]].values()
            full = "".join(normalize(d["content"]) for d in sorted(rows, key=lambda d: d["index"]))
            _require(not re.search(c["absent"], full))
        else:
            _require(len(gold) == (2 if kind in ("steps", "pair") else 1))
            _require({r["item"] for r in gold} == set(items))
            _require(c["checks"] and c["key"])
            for pattern in c["checks"]:
                _require(not re.search(pattern, "") and re.search(pattern, normalize(REF.sub("", c["key"]))))
    hashes = {doc["source_file_sha256"] for n in products for doc in catalog[by_name[n]].values()}
    _require(len(hashes) == len(products) == 32 and all(re.fullmatch("[0-9a-f]{64}", h or "") for h in hashes))
    return dict(total=len(cases), scored_sources=sum(len(c["gold"]) for c in cases),
                setup_turns=sum(len(c["setup"]) for c in cases), models=len(products), files=len(hashes),
                groups=dict(COUNTS), styles=dict(Counter(c["style"] for c in cases)),
                historical_questions=len(prior), historical_sources=len(historic))


def _validated(cases):
    before = active()
    stamps = _read(AUDIT / "summary.json")["manifests"]
    by_name = {name: v for v, name, path in before}
    _require(len(before) == len(by_name) == 81 and set(stamps) == set(by_name.values()))
    catalog = {}
    for i, (v, name, path) in enumerate(before, 1):
        rows = backup(path)
        _require(manifest(rows) == stamps[v] and all(
            r["import_version"] == v and r["item_name"] == name for r in rows))
        catalog[v] = {row["pk"]: row for row in rows}
        _require(len(catalog[v]) == len(rows))
        if i % 20 == 0:
            info(f"frozen manual checks {i}/{len(before)}")
    summary = _check_cases(cases, catalog, by_name)
    _require(active() == before)
    stats = dict(schema=1, snapshot=fingerprint(stamps), active=len(before), summary=summary,
                 history=_history_digest())
    return before, catalog, stats


def _load():
    lock = LOCK.read_bytes()
    _require(sha256(lock).hexdigest() == SEAL)
    frozen = json.loads(lock)
    _require(frozen["history"] == _history_digest())
    data = SUITE.read_bytes()
    _require(sha256(data).hexdigest() == frozen.pop("cases_sha256"))
    cases = json.loads(data)["cases"]
    before, catalog, stats = _validated(cases)
    _require(frozen == stats)
    return before, cases, catalog


def load_suite():
    """兼容 P32 接口。先核验清单和原始字节。避免异常夹带题目或切片 ID。"""
    try:
        return _load()
    except Exception as exc:
        raise ValueError(f"blind verification failed ({type(exc).__name__})") from None


def verify():
    info("P33 read-only blind verification started")
    before, cases, _ = load_suite()
    info(f"sealed cases={len(cases)} versions={len(before)} sources={sum(len(c['gold']) for c in cases)} "
         f"setup={sum(len(c['setup']) for c in cases)} sha256={SEAL}")


if __name__ == "__main__":
    execute(verify)
