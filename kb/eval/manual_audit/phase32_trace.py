"""在已揭晓的 P29 题上追踪单路检索，仅记录数值和结构特征。"""
import argparse
import asyncio
from datetime import datetime
import os
import re
import secrets
from unittest.mock import patch

from .catalog import ROOT, active, execute, info
from .phase29_blind import SEAL, assess, load_suite, normalize
from .gpu_preview import Trial, run_one
from .phase28_run import blind_grade
from kb.eval.phase25.common import save

OUT = ROOT / "outputs/retrieval_eval/p32_quality_20261219/retrieval"


async def trace(profile, code):
    from app.query_process.agent.nodes import node_rerank as rank
    from kb.query_process.main_graph import build_query_graph
    from kb.milvus_client import milvus_client

    info(f"trace {profile} {code}")
    before, cases, sources = load_suite()
    i, case = next((i, c) for i, c in enumerate(cases) if c["id"] == code)
    if len(case["gold"]) != 1 or len(case["items"]) != 1:
        raise ValueError("single target required")
    target = case["gold"][0]
    def source(d):
        return sources[target["version"]][d["pk"]]

    score = rank.score_documents
    calls = []

    def observe(query, docs, *args, **kwargs):
        scored = score(query, docs, *args, **kwargs)
        stats = []
        for row in scored:
            d = row["doc"]
            body = normalize(d["text"])
            stats.append(dict(index=source(d)["index"], gold=d["pk"] == target["pk"],
                              ranks=d.get("source_ranks", {}), score=round(row["score"], 6),
                              length=len(body), table=bool(re.search(r"<td\b", d["text"], re.I)),
                              section=source(d).get("section_index"),
                              terms=[normalize(t) in body for t in target["terms"]]))
        calls.append(dict(query_chars=len(query), rewritten=query != case["query"],
                          has_number_anchor=bool(re.search(r"(?:编号|序号|标号)\s*\d+", query)),
                          stats=stats))
        return scored

    def grade(result):
        row = blind_grade(assess, case, result, sources)
        for name in ("rrf_chunks", "reranked_docs", "context_chunks"):
            row[name] = [source(d)["index"] for d in result.get(name, [])]
        return row

    try:
        graph = build_query_graph()
        with patch.object(rank, "score_documents", observe):
            row = await run_one(graph, profile, Trial(None, dict(scope=secrets.token_hex(32)), profile, False),
                                i, case["query"], set(case["items"]), 1, score_result=grade)
            if "error" in row:
                info(f"error={row['error']} at={row['locations']}")
                raise ValueError("incomplete trace")
    finally:
        milvus_client.close()
    if before != active() or len(calls) not in (1, 2):
        raise ValueError("invalid trace")
    path = OUT / (profile + "_" + datetime.now().strftime("%H%M%S_%f") + ".json")
    save(path, dict(profile=profile, seal=SEAL, case=code, row=row, calls=calls))
    info(f"trace {path.name} complete={row['complete']}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--profile", choices=("p31-scope", "p32-retrieval"), default="p31-scope")
    cli.add_argument("--case", required=True)
    args = cli.parse_args()
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2", ANSWER_LLM_TEMPERATURE="0")
    execute(lambda: asyncio.run(trace(args.profile, args.case)))
