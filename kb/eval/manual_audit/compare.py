"""Paired context replay. Candidate generation never receives evaluation labels."""
import argparse
from collections import defaultdict
import csv
import json
from pathlib import Path
import re
import unicodedata

from kb.eval.manual_audit.catalog import ROOT, execute, info, source_key, ref
from kb.eval.manual_audit.features import IMAGE, adjacent, heading
from kb.eval.manual_audit.probe import SEAL, cases_and_sources

ARMS = {"base": (False, "none"), "title": (True, "none"), "near": (False, "all"),
        "both": (True, "all"), "selective": (True, "signals")}


def canonical(t):
    text = unicodedata.normalize("NFKC", IMAGE.sub("", t))
    return re.sub(r"\s+|<[^>]*>", "", text).casefold()


def signals(out):
    edges = set()
    for filename in ("04_steps.csv", "02_tables.csv"):
        with (out/filename).open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                if any(row.get(k) == "True" for k in ("same_section", "repair_join", "possible_join")):
                    edges.add((row["version"], row["chunk"]))
    return edges


def assemble(context, source, index, edges, titles, neighbors, *, limit=24000, single=8000, cap=10):
    """Protect the original evidence first. Add entire neighbors as independently attributable docs."""
    docs = {}
    remain = limit
    for hit in context:
        pk = int(hit["pk"])
        text = source[pk]["content"].strip()[:hit["chars"]]
        if pk in docs or len(text) > single or len(text) > remain or len(docs) >= cap:
            raise ValueError("invalid initial budget")
        docs[pk] = text
        remain -= len(text)
    seeds = list(docs)
    if neighbors != "none":
        for pk in seeds:
            c = source[pk]
            for delta in (-1, 1):
                n = index.get((*source_key(c), c["index"]+delta))
                if not n or n["pk"] in docs:
                    continue
                left, right = (c, n) if delta > 0 else (n, c)
                if not adjacent(left, right):
                    continue
                if neighbors == "signals" and (right["import_version"], right["source_chunk_id"]) not in edges:
                    continue
                extra = n["content"].strip()
                if not extra or len(extra)>min(single, remain) or len(docs) >= cap:
                    continue
                docs[n["pk"]] = extra
                remain -= len(extra)
    if titles:
        for pk, text in docs.items():
            path = heading(source[pk])
            prefix = " > ".join(path) + "\n"
            if path and path[-1] not in text and len(prefix) <= min(remain, single-len(text)):
                docs[pk] = prefix + text
                remain -= len(prefix)
    return docs


def labels(case, source):
    by_id = {(c["source_chunk_id"], c["index"]): c for c in source.values()}
    gold = {}
    for point in case["gold"]:
        c = by_id[point["chunk"], point["idx"]]
        if not all(canonical(t) in canonical(c["content"]) for t in point["terms"]):
            raise ValueError("missing gold anchor")
        if point["heading"] and point["heading"] not in heading(c):
            raise ValueError("missing heading label")
        gold[c["pk"]] = point
    return gold


def measure(docs, source, gold):
    hits = 0
    for pk, point in gold.items():
        if pk not in docs or not all(canonical(t) in canonical(docs[pk]) for t in point["terms"]):
            continue
        c = source[pk]
        if point["heading"] and not any(
                source_key(c) == source_key(source[k]) and c["section_index"] == source[k]["section_index"]
                and canonical(point["heading"]) in canonical(text) for k, text in docs.items()):
            continue
        hits += 1
    return dict(complete=hits==len(gold), matched=hits, chunks_complete=set(gold)<=set(docs),
                chars=sum(len(t) for t in docs.values()), ids=[str(pk) for pk in docs])


def truncation(tk, question, source, gold):
    """Measure actual anchor availability in the unpadded right-truncated document half."""
    hidden = []
    for pk, point in gold.items():
        c = source[pk]
        text = (c["file_title"].strip()+"\n"+c["content"].strip()).strip()
        enc = tk.encode(question, text)
        end = max((b for seq, (_, b) in zip(enc.sequence_ids, enc.offsets) if seq==1), default=0)
        if not all(canonical(t) in canonical(text[:end]) for t in point["terms"]):
            hidden.append(str(pk))
    return hidden


def summarize(rows):
    result = dict(cases=len(rows), pool_all=sum(r["pool_all"] for r in rows),
                  pool_any=sum(r["pool_any"] for r in rows),
                  empty=sum(not r["arms"]["base"]["ids"] for r in rows),
                  hidden_cases=sum(bool(r["hidden"]) for r in rows),
                  hidden_in_pool=sum(bool(set(r["hidden"]) & set(r["pool"])) for r in rows))
    for arm in ARMS:
        vals = [r["arms"][arm] for r in rows]
        result[arm] = dict(complete=sum(v["complete"] for v in vals),
                           chunks_complete=sum(v["chunks_complete"] for v in vals),
                           mean_chars=round(sum(v["chars"] for v in vals)/len(vals), 1),
                           added=sum(len(v["ids"]) - len(r["arms"]["base"]["ids"]) for v, r in zip(vals, rows)),
                           gained=[r["id"] for r in rows if not r["arms"]["base"]["complete"]
                                   and r["arms"][arm]["complete"]],
                           lost=[r["id"] for r in rows if r["arms"]["base"]["complete"]
                                 and not r["arms"][arm]["complete"]])
    return result


def compare(out):
    from app.lm.reranker_utils import load_reranker_config
    from kb.eval.manual_audit.audit import write_csv
    from tokenizers import Tokenizer
    from app.query_process.agent.nodes.node_answer_output import MAX_CONTEXT_CHARS, MAX_DOC_CHARS
    _, cases, catalog = cases_and_sources(out)
    retrieval = json.loads((out/"retrieval.json").read_text(encoding="utf8"))
    if retrieval["seal"] != SEAL or [c["id"] for c in cases] != [r["id"] for r in retrieval["results"]]:
        raise ValueError("invalid replay inputs")
    rr = load_reranker_config()
    tk = Tokenizer.from_file(str(ROOT / rr.model_path / "tokenizer.json"))
    tk.no_padding()
    tk.enable_truncation(max_length=rr.max_length)
    edges = signals(out)
    rows, groups, detail = [], defaultdict(list), []
    for case, hits in zip(cases, retrieval["results"], strict=True):
        source = catalog[case["version"]]
        index = {ref(c):c for c in source.values()}
        contexts = {arm: assemble(hits["context"], source, index, edges, title, near,
                                   limit=MAX_CONTEXT_CHARS, single=MAX_DOC_CHARS)
                    for arm, (title, near) in ARMS.items()}
        gold = labels(case, source)
        pools = set(map(int, hits["pool"]))
        row = dict(id=case["id"], pool=hits["pool"], pool_all=set(gold)<=pools, pool_any=bool(set(gold)&pools),
                   hidden=truncation(tk, case["query"], source, gold),
                   arms={k: measure(v, source, gold) for k,v in contexts.items()})
        groups[case["id"][0]].append(row)
        rows.append(row)
        def indices(values):
            return " / ".join(str(source[int(pk)]["index"]) for pk in values)
        detail.append(dict(题号=case["id"], 商品=case["item"], 问题=case["query"], 标准切片=indices(gold),
                           候选齐全=row["pool_all"], 重排截断涉及标准词=bool(row["hidden"]),
                           原始入选=indices(hits["kept"]), 原始齐全=row["arms"]["base"]["complete"],
                           仅标题=row["arms"]["title"]["complete"], 仅邻片=row["arms"]["near"]["complete"],
                           标题和邻片=row["arms"]["both"]["complete"],
                           按需补片=row["arms"]["selective"]["complete"],
                           按需后切片=indices(contexts["selective"]), 原始字数=row["arms"]["base"]["chars"],
                           按需后字数=row["arms"]["selective"]["chars"]))
    report = dict(seal=SEAL, summary=summarize(rows), groups={k:summarize(v) for k,v in groups.items()},
                  results=rows)
    (out/"paired.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    write_csv(out/"cases.csv", list(detail[0]), detail)
    info(f"paired cases={len(rows)} arms={len(ARMS)} output={out.name}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    compare(parser.parse_args().output)


if __name__ == "__main__":
    execute(main)
