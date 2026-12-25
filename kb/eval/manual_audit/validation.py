"""Paired single-question evaluation. Original input scores shared across arms on CPU only."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from kb.eval.manual_audit.catalog import active, backup, execute, fingerprint, info, manifest
from kb.eval.manual_audit.compare import labels, measure
from kb.eval.manual_audit.probe import search, SEAL

LOCK = "7128a65fdee235946b82a642fd7bbbdcad3040372f9d6973e39fe2c9e286f68a"
BASE, NEW = "p26-subject", "p27-manual"


def load_suite(audit, dev=False):
    name = "cases.json" if dev else "independent_p27.json"
    suite = json.loads(Path(__file__).with_name(name).read_text(encoding="utf8"))
    stats = json.loads((audit/"summary.json").read_text(encoding="utf8"))
    if fingerprint(suite) != (SEAL if dev else LOCK) or fingerprint(stats["manifests"]) != suite["snapshot"]:
        raise ValueError("unexpected benchmark or snapshot")
    before = active()
    if {v for v, _, _ in before} != set(stats["manifests"]):
        raise RuntimeError("version drift")
    versions = {c["version"] for c in suite["cases"]}
    if not dev:
        prior = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf8"))
        if versions & {c["version"] for c in prior["cases"]}:
            raise ValueError("test manuals overlap")
    catalog = {}
    for version, name, path in before:
        if version in versions:
            cs = backup(path)
            if manifest(cs) != stats["manifests"][version]:
                raise RuntimeError("backup drift")
            catalog[version] = {c["pk"]: c for c in cs}
    return before, suite["cases"], catalog


def elapsed(start):
    return round(1000*(perf_counter()-start), 2)


def pack(docs, case, source):
    values = {}
    for doc in docs:
        pk = doc["pk"]
        if (doc["import_version"] != case["version"] or doc["item_name"] != case["item"]
                or not source[pk]["content"].strip().startswith(doc["text"])
                or doc["source_chunk_id"] != source[pk]["source_chunk_id"] or pk in values):
            raise ValueError("source mismatch")
        values[pk] = doc.get("section_path", "")+"\n"+doc["text"]
    if len(values)>10 or sum(map(len,values.values()))-len(values)>24000:
        raise ValueError("budget")
    measured = measure(values, source, labels(case, source)) if case["gold"] else {}
    return dict(complete=measured.get("complete"), chunks=measured.get("chunks_complete"),
                ids=[str(d["pk"]) for d in docs], titles=sum(bool(d.get("section_path")) for d in docs),
                extra=sum(bool(d.get("neighbor_of")) for d in docs),
                chars=sum(map(len,values.values()))-len(values))


def primary(c, hits):
    from app.query_process.agent.nodes.node_rrf import node_rrf
    state = dict(original_query=c["query"],rewritten_query=c["query"],item_names=[c["item"]],
                 embedding_chunks=hits,retrieval_plan=dict(enabled_directions=["question_vector"],
                                                           rrf_k=60,rrf_top_k=10))
    state.update(node_rrf(state))
    return state


def record(docs):
    return [dict(pk=str(d["pk"]),score=d["rerank_score"]) for d in docs]


def trial(c, client, settings, metric, source, retime=False):
    from app.query_process.agent.nodes import node_rerank as rank
    from app.query_process.agent.nodes.node_answer_output import select_answer_documents
    from app.query_process.tuning import use_query_profile, current_query_tuning

    with use_query_profile(NEW):
        start = perf_counter()
        hits = search(client,settings,metric,current_query_tuning(),c["query"],c["item"],c["version"])
        search_ms = elapsed(start)
        if not hits or any(h["content"] != source[h["pk"]]["content"] for h in hits):
            raise RuntimeError("pool drift")
        state = primary(c, hits)
        result = dict(id=c["id"], pool=[str(d["pk"]) for d in state["rrf_chunks"]], search_ms=search_ms)
        original = rank.score_pairs
        saved = []
        def capture(q, texts, config):
            scores = original(q, texts, config)
            saved.append((q, texts, scores))
            return scores
        with patch.object(rank, "score_pairs", capture):
            start = perf_counter()
            enhanced = rank.node_rerank(state)
            score_ms = elapsed(start)
        start = perf_counter()
        docs = select_answer_documents({**state, **enhanced})
        context_ms = elapsed(start)
        result[NEW] = dict(**pack(docs,c,source), kept=record(enhanced["reranked_docs"]),
                           score_ms=score_ms, context_ms=context_ms, views=len(saved[0][1]))
    with use_query_profile(BASE):
        clean = deepcopy(hits)
        for h in clean:
            h.pop("metadata", None)
        state = primary(c, clean)
        def share(q, texts, config):
            question, inputs, scores = saved[0]
            if q != question or inputs[:len(texts)] != texts or len(texts)!=len(hits):
                raise ValueError("inconsistent paired input")
            return scores[:len(texts)]
        with patch.object(rank,"score_pairs",share):
            baseline = rank.node_rerank(state)
        start = perf_counter()
        docs = select_answer_documents({**state, **baseline})
        context_ms = elapsed(start)
        result[BASE] = dict(**pack(docs,c,source), kept=record(baseline["reranked_docs"]),
                            context_ms=context_ms, views=len(hits))
        if retime:
            start = perf_counter()
            actual = rank.node_rerank(state)
            result[BASE]["score_ms"] = elapsed(start)
            result["retime_match"] = [d["pk"] for d in actual["reranked_docs"]] == [d["pk"] for d in baseline["reranked_docs"]]
    return result


def run(audit,out,dev):
    os.environ.update(CUDA_VISIBLE_DEVICES="", BGE_M3_DEVICE="cpu", RERANKER_DEVICE="cpu",
                      BGE_M3_USE_FP16="false", RERANKER_USE_FP16="false", HF_HUB_OFFLINE="1")
    from kb.eval.phase25.runtime import device_setup
    device_setup("cpu")
    from kb.milvus_client import milvus_client
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings, inspect_search_collection
    before, cases, catalog = load_suite(audit,dev)
    cfg = load_search_settings()
    if cfg.bge_device != "cpu":
        raise RuntimeError("CPU only")
    client = milvus_client.get_client(cfg)
    path = out/("development.json" if dev else "independent.json")
    out.mkdir(parents=True, exist_ok=True)
    report = dict(seal=SEAL if dev else LOCK,verified=False,results=[])
    info(f"validation start cases={len(cases)} device=cpu")
    try:
        metric = inspect_search_collection(client,cfg,cfg.embedding_dimension)
        for c in cases:
            row = trial(c,client,cfg,metric,catalog[c["version"]],c["id"] in {"T2","T5","S2","C2"})
            report["results"].append(row)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(report,indent=2),encoding="utf8")
            tmp.replace(path)
            info(f"validation completed={len(report['results'])}/{len(cases)}")
        if active()!=before:
            raise RuntimeError("version drift")
        report["verified"] = True
        path.write_text(json.dumps(report,indent=2),encoding="utf8")
        info(f"verified output={out.name}")
    finally:
        milvus_client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--audit",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--dev",action="store_true")
    args = parser.parse_args()
    run(args.audit,args.output,args.dev)


if __name__=="__main__":
    execute(main)
