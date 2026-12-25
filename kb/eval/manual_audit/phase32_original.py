"""原题两路向量诊断，不经过意图、改写与回答。仅使用已揭晓的功能题。"""
from datetime import datetime
import os
from unittest.mock import patch

from app.query_process.tuning import use_query_profile
from app.query_process.agent.nodes.node_search_embedding import perform_embedding_search, load_search_settings
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from app.query_process.agent.nodes.node_rrf import node_rrf
from app.query_process.agent.nodes import node_rerank as rank
from kb.eval.phase25.common import save
from .catalog import active, execute, info
from .phase32_trace import OUT, SEAL, load_suite


def run():
    from kb.milvus_client import milvus_client

    info("original question probe")
    before, cases, _ = load_suite()
    rows = []
    settings = load_search_settings()
    plan = dict(enabled_directions=["question_vector", "hyde_vector"], rrf_k=60, rrf_top_k=10,
                rrf_weights={"question_vector": 1., "hyde_vector": 1.})
    with use_query_profile("p31-scope"):
        try:
            for case in cases:
                if case["id"] not in {"V02", "V08"}:
                    continue
                q, names = case["query"], case["items"]
                state = dict(original_query=q, rewritten_query=q, item_names=names,
                             retrieval_plan=plan, query_execution_mode="live")
                first = perform_embedding_search(q, names, settings)["chunks"]
                hypo = node_search_embedding_hyde(state)
                if hypo["retrieval_results"]["hyde_vector"]["status"] != "complete":
                    raise RuntimeError("HyDE unavailable")
                second = hypo["hyde_embedding_chunks"]
                pool = node_rrf(dict(state, embedding_chunks=first, hyde_embedding_chunks=second))["rrf_chunks"]
                scores = {}
                original = rank.score_documents

                def observe(*args, **kwargs):
                    result = original(*args, **kwargs)
                    scores.update({r["doc"]["pk"]: round(r["score"], 5) for r in result})
                    return result

                with patch.object(rank, "score_documents", observe):
                    kept = rank.node_rerank(dict(state, rrf_chunks=pool))["reranked_docs"]
                for gold in case["gold"]:
                    pk = gold["pk"]
                    record = dict(case=case["id"], index=gold["index"], score=scores.get(pk))
                    for label, data in zip(("original", "hyde", "rrf", "rerank"), (first, second, pool, kept)):
                        if any(d["item_name"] not in names for d in data):
                            raise ValueError("scope drift")
                        ids = [d["pk"] for d in data]
                        record[label] = ids.index(pk) + 1 if pk in ids else None
                        if pk in ids:
                            d = data[ids.index(pk)]
                            if d["source_chunk_id"] != gold["chunk"] or d["import_version"] != gold["version"]:
                                raise ValueError("source mismatch")
                    rows.append(record)
                info(f"case={case['id']} count={len(kept)}")
        finally:
            milvus_client.close()
    if before != active() or len(rows) != 3:
        raise RuntimeError("catalog drift")
    path = OUT / ("original_" + datetime.now().strftime("%H%M%S_%f") + ".json")
    save(path, dict(config="p31-scope", seal=SEAL, rows=rows))
    info(f"verified {path.name}")


if __name__ == "__main__":
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2")
    execute(run)
