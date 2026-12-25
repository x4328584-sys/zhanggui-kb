"""Replay the query-vector branch with an explicit immutable version filter. No registry writes."""
import argparse
import json
import os
from pathlib import Path

from kb.eval.manual_audit.catalog import active, backup, execute, fingerprint, info, manifest

SEAL = "098a034330fa7877b21c994c24ca58fcc1b57dd048883d7fb1a74ef4c4714b0f"


def cases_and_sources(out):
    suite = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf8"))
    stats = json.loads((out/"summary.json").read_text(encoding="utf8"))
    if fingerprint(suite) != SEAL or fingerprint(stats["manifests"]) != suite["snapshot"]:
        raise ValueError("sealed suite or snapshot changed")
    before = active()
    if {v for v, _, _ in before} != set(stats["manifests"]):
        raise RuntimeError("live versions changed")
    catalog = {}
    for version, name, path in before:
        if not any(case["version"] == version for case in suite["cases"]):
            continue
        rows = backup(path)
        if manifest(rows) != stats["manifests"][version]:
            raise ValueError("local source changed")
        catalog[version] = {c["pk"]: c for c in rows}
    return before, suite["cases"], catalog


def search(client, settings, metric, policy, q, name, version):
    from pymilvus import WeightedRanker
    from kb.import_process.bge_embeddings import encode_bge_texts
    from kb.milvus_client import build_hybrid_search_requests
    from kb.milvus_versions import version_filter
    from app.query_process.agent.nodes.node_search_embedding import OUTPUT_FIELDS, normalize_search_hits

    vectors = encode_bge_texts([q], settings)
    d, s = policy.candidate_limits
    requests = build_hybrid_search_requests(vectors["dense"][0], vectors["sparse"][0],
        dense_params={"metric_type": metric}, sparse_params={"metric_type": "IP"},
        expr=version_filter(name, version), limit=policy.branch_top_k, dense_limit=d, sparse_limit=s)
    hits = client.hybrid_search(collection_name=settings.milvus_chunk_collection, reqs=requests,
        ranker=WeightedRanker(*policy.ranker_weights, norm_score=True), limit=policy.branch_top_k,
        output_fields=OUTPUT_FIELDS, timeout=settings.timeout, consistency_level="Strong")
    return normalize_search_hits(hits, settings.milvus_chunk_collection, [name])


def replay(out):
    os.environ.update(CUDA_VISIBLE_DEVICES="", BGE_M3_DEVICE="cpu", RERANKER_DEVICE="cpu",
                      BGE_M3_USE_FP16="false", RERANKER_USE_FP16="false", HF_HUB_OFFLINE="1")
    from kb.eval.phase25.runtime import device_setup
    device_setup("cpu")
    from kb.milvus_client import milvus_client
    from app.query_process.tuning import use_query_profile, current_query_tuning
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings, inspect_search_collection
    from app.query_process.agent.nodes.node_rrf import node_rrf
    from app.query_process.agent.nodes.node_rerank import node_rerank
    from app.query_process.agent.nodes.node_answer_output import select_answer_documents

    before, cases, catalog = cases_and_sources(out)
    config = load_search_settings()
    if config.bge_device != "cpu":
        raise RuntimeError("isolated CPU required")
    client = milvus_client.get_client(config)
    try:
        metric = inspect_search_collection(client, config, config.embedding_dimension)
        with use_query_profile("p26-subject"):
            tuning = current_query_tuning()
            results = []
            info(f"cpu replay cases={len(cases)} candidates={tuning.candidate_limits} top={tuning.branch_top_k}")
            for case in cases:
                q, name, v = case["query"], case["item"], case["version"]
                hits = search(client, config, metric, tuning, q, name, v)
                source = catalog[v]
                if not hits or any(h.get("import_version") != v or
                                   source[h["pk"]]["content"] != h["content"] or
                                   source[h["pk"]]["source_chunk_id"] != h["source_chunk_id"] for h in hits):
                    raise RuntimeError("query hits do not match verified manual")
                state = dict(original_query=q, rewritten_query=q, item_names=[name], embedding_chunks=hits,
                             retrieval_plan=dict(enabled_directions=["question_vector"], rrf_k=60,
                                                 rrf_top_k=tuning.rrf_top_k))
                state.update(node_rrf(state))
                state.update(node_rerank(state))
                docs = select_answer_documents(state)
                result = dict(id=case["id"], pool=[str(h["pk"]) for h in state["rrf_chunks"]],
                              kept=[str(h["pk"]) for h in state["reranked_docs"]],
                              context=[dict(pk=str(h["pk"]), chars=len(h["text"])) for h in docs])
                results.append(result)
                info(f"completed={len(results)}/{len(cases)} pool={len(hits)} context={len(docs)}")
            if active() != before:
                raise RuntimeError("active versions changed")
            payload = dict(seal=SEAL, profile="p26-subject", device="cpu", ann=tuning.candidate_limits,
                           top=tuning.branch_top_k, directions=["question_vector"], results=results)
            (out/"retrieval.json").write_text(json.dumps(payload, indent=2), encoding="utf8")
            info(f"verified output={out.name} cases={len(results)}")
    finally:
        milvus_client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    replay(parser.parse_args().output)


if __name__ == "__main__":
    execute(main)
