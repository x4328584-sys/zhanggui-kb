"""Exploratory reranking of the frozen long-table group, on the identical eight candidates."""
import argparse
import json
import os
from pathlib import Path

from kb.eval.manual_audit.catalog import ROOT, active, execute, info
from kb.eval.manual_audit.compare import labels, measure
from kb.eval.manual_audit.features import PART
from kb.eval.manual_audit.probe import SEAL, cases_and_sources
from kb.eval.manual_audit.sensitivity import compact_table


def additional_views(text, title, fits):
    """Extra scoring views only. No invented headers and no merging across chunks."""
    if not PART.search(text) or fits(title+text):
        return []
    windows = []
    current = ""
    for row in compact_table(text).splitlines():
        row = row.strip()
        if not row:
            continue
        candidate = (current+"\n"+row).strip()
        if fits(title+candidate):
            current = candidate
            continue
        if current:
            windows.append(title+current)
        if not fits(title+row):
            return []  # A single row cannot safely be split.
        current = row
    if current:
        windows.append(title+current)
    return windows


def rescore(question, pool, source, tk, config):
    from app.lm.reranker_utils import score_pairs
    from app.query_process.agent.nodes.node_rerank import select_evidence

    def fits(text):
        return len(tk.encode(question, text).ids) <= config.max_length

    views = []
    docs = {}
    for pk in pool:
        c = source[pk]
        title = c["file_title"].strip()+"\n"
        text = c["content"].strip()
        docs[pk] = dict(source="local", source_type="milvus", item_name=c["item_name"],
                        pk=pk, text=text, file_title=c["file_title"], title=c["file_title"])
        for v in [title+text, *additional_views(text, title, fits)]:
            views.append((pk, v))
    scores = score_pairs(question, [text for _, text in views], config)
    best = {}
    for (pk, _), score in zip(views, scores, strict=True):
        best[pk] = max(score, best.get(pk, 0))
    ranked = sorted([dict(doc=docs[pk], score=best[pk]) for pk in pool], key=lambda row:-row["score"])
    selected = select_evidence(ranked, query=question, item_names=[docs[pool[0]]["item_name"]])
    return [dict(row["doc"], score=row["score"], rerank_score=row["score"]) for row in selected], len(views)


def run(out):
    os.environ.update(CUDA_VISIBLE_DEVICES="", BGE_M3_DEVICE="cpu", RERANKER_DEVICE="cpu",
                      RERANKER_USE_FP16="false", HF_HUB_OFFLINE="1")
    from kb.eval.phase25.runtime import device_setup
    device_setup("cpu")
    from app.lm.reranker_utils import load_reranker_config
    from app.query_process.tuning import use_query_profile
    from app.query_process.agent.nodes.node_answer_output import select_answer_documents
    from tokenizers import Tokenizer
    rr = load_reranker_config()
    tk = Tokenizer.from_file(str(ROOT/rr.model_path/"tokenizer.json"))
    tk.no_padding()
    tk.no_truncation()
    before, cases, catalog = cases_and_sources(out)
    paired = json.loads((out/"paired.json").read_text(encoding="utf8"))
    if paired["seal"] != SEAL:
        raise ValueError("incorrect suite")
    results = []
    info("cpu table scoring start")
    with use_query_profile("p26-subject"):
        for c, r in zip(cases, paired["results"], strict=True):
            if c["id"] != r["id"]:
                raise ValueError("unexpected order")
            if not c["id"].startswith("T"):
                continue
            src = catalog[c["version"]]
            pool = list(map(int, r["pool"]))
            kept, n = rescore(c["query"], pool, src, tk, rr)
            docs = select_answer_documents(dict(original_query=c["query"], rewritten_query=c["query"],
                                            item_names=[c["item"]], reranked_docs=kept))
            score = measure({doc["pk"]:doc["text"] for doc in docs}, src, labels(c, src))
            results.append(dict(id=c["id"], candidates=len(pool), views=n,
                                before=r["arms"]["base"], after=score))
            info(f"table cases={len(results)} views={n} kept={len(docs)}")
    if before != active():
        raise RuntimeError("active versions changed")
    (out/"table_probe.json").write_text(json.dumps(dict(seal=SEAL, results=results), indent=2), encoding="utf8")
    info(f"output={out.name} cases={len(results)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args().output)


if __name__ == "__main__":
    execute(main)
