"""重取一次当前操作题的证据，固定顺序交替回放。独立报告，不覆盖主测结果。"""
import argparse
import asyncio
from datetime import datetime
import os

from .catalog import active, execute, info
from .phase29_blind import assess, load_suite
from .phase30_independent import ask, exclusive
from .phase32_integration import ARMS, OUT, stamp
from app.query_process.tuning import use_query_profile


async def probe(case_id):
    from app.lm.answer_utils import generate_answer
    from app.query_process.agent.nodes.node_answer_output import build_answer_prompt
    from kb.query_process.main_graph import build_query_graph
    from kb.milvus_client import milvus_client
    frozen = stamp()
    before, cases, sources = load_suite()
    case, = (c for c in cases if c["id"] == case_id and c["gold"])
    try:
        graph = build_query_graph()
        base, calls = await ask(graph, ARMS[1], case["query"])
        docs = base.get("context_chunks") or []
        initial = assess(case, base, sources)
        if not calls or not initial["complete"] or not initial["source_valid"]:
            raise ValueError("incomplete probe source")
        prompts = {}
        for arm in ARMS:
            with use_query_profile(arm):
                prompts[arm] = build_answer_prompt(base, docs)

        async def generate(arm):
            parts = []
            async def emit(text):
                parts.append(text)
            with use_query_profile(arm):
                text = await generate_answer(prompts[arm],is_stream=True,emit_delta=emit)
            if text != "".join(parts):
                raise ValueError("stream mismatch")
            return assess(case,dict(base, answer=text),sources)
        rows = {arm:[] for arm in ARMS}
        for n in range(3):
            for arm in ARMS[::1 if n%2 == 0 else -1]:
                rows[arm].append(await generate(arm))
            info(f"paired citation probe round={n+1}")
        if stamp()!=frozen or active()!=before:
            raise ValueError("drift")
        summary = {arm:{k:sum(bool(r[k]) for r in data)
                       for k in ("strict","complete","all_sources_cited","key_phrases","invalid_marker")}
                   for arm,data in rows.items()}
        path = OUT / ("citation_"+datetime.now().strftime("%H%M%S_%f")+".json")
        exclusive(path, dict(code=frozen,probe_only=True,case=case_id,documents=len(docs),
                       same_prompt=prompts[ARMS[0]]==prompts[ARMS[1]],initial=initial,rounds=3,summary=summary))
        info(f"complete {path.name}")
    finally:
        milvus_client.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case_id")
    args = parser.parse_args()
    os.environ.update(BGE_M3_DEVICE="cuda:0", RERANKER_DEVICE="cuda:0", BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true", RERANKER_BATCH_SIZE="2", ANSWER_LLM_TEMPERATURE="0",
                      INTENT_LLM_TEMPERATURE="0")
    asyncio.run(probe(args.case_id))


if __name__ == "__main__":
    execute(main)
