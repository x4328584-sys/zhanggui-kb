"""固定 P29 证据、问题与评分，交错回放 P31 和仅改变回答的 P32。"""
import asyncio
from collections import Counter
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import os
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
import unicodedata

from kb.eval.phase25.common import save
from .catalog import ROOT, active, execute, info
from .gpu_preview import failure
from .phase29_answer_gap import KINDS, _TAG, multi_question, split_grade, stamp
from .phase28_blind import REF, reference_numbers
from .phase29_pairs import grade, load_pairs
from .validate_answers import restore


ARMS = ("p31-scope", "p32-answer")
ROUNDS = (1, 2, 3)
OUT = ROOT / "outputs/retrieval_eval/p32_quality_20261219/answer"


def code_stamp():
    files = (Path(__file__), Path(__file__).with_name("validate_answers.py"),
             ROOT / "app/query_process/agent/prompts/attribute_evidence.py",
             ROOT / "app/query_process/citation_check.py")
    return {**stamp(), **{p.name: sha256(p.read_bytes()).hexdigest() for p in files}}


def score_answer(case, kind, answer, count, first):
    """保留历史通过口径。另查有据行是否仅引标准来源、缺口是否无引文且纯句。"""
    value = unicodedata.normalize("NFKC", answer)
    good = value if kind == "positive" else None
    gap = value if kind == "negative" else None
    if kind == "partial":
        score = split_grade(case, answer, count, first)
        if score["tagged"]:
            a, b = _TAG.finditer(value)
            parts = value[a.end():b.start()], value[b.end():]
            good, gap = parts if first else parts[::-1]
    else:
        score = grade(case, kind, answer, count)
    if kind != "negative":
        score["only_gold"] = good is not None and reference_numbers(good) == ({case["gold"]}, 0)
    if kind != "positive":
        score["gap_uncited"] = gap is not None and not REF.search(gap)
        score["gap_only"] = gap is not None and gap.strip().rstrip("。.") == "当前手册资料未说明该项"
    return score


async def generate(case, kind, profile, source, collection):
    from app.query_process.agent.nodes.node_answer_output import node_answer_output
    from app.query_process.tuning import use_query_profile
    from kb.query_process.context import QueryContext

    if kind == "partial":
        q, first = multi_question(case)
    else:
        q, first = case["item"] + "，" + case[kind], None
    docs = restore([dict(pk=r["pk"], score=1.) for r in case["refs"]], source, "p27-manual", collection)
    expected = [(d["pk"], d["text"], d["evidence_id"]) for d in docs]
    state = dict(original_query=q, rewritten_query=q, item_names=[case["item"]], chat_history=[],
                 reranked_docs=docs, is_stream=True)
    parts = []

    async def emit(event, payload):
        if event == "delta":
            parts.append(payload["text"])

    ctx = QueryContext(emit=emit, history_store=None, allow_web_search=False, defer_answer_persistence=True)
    started = monotonic()
    with use_query_profile(profile):
        result = await node_answer_output(state, SimpleNamespace(context=ctx))
    elapsed = round((monotonic() - started) * 1000)
    final = result["context_chunks"]
    answer = result["answer"]
    if (result["answer_status"] != "generated" or result["history_assistant_saved"] or "".join(parts) != answer
            or [d["evidence_id"] for d in result["answer_citations"]] != [ref for _, _, ref in expected]
            or [(d["pk"], d["text"], d["evidence_id"]) for d in final] != expected):
        raise ValueError("evidence, stream or history changed")
    return dict(score=score_answer(case, kind, answer, len(final), first),
                positive_first=first, sources=len(final), elapsed_ms=elapsed)


def summarize(rows, pairs):
    expected = {(n, c["id"], kind, profile) for n in ROUNDS for c in pairs
                for kind in KINDS for profile in ARMS}
    actual = {(r["round"], r["id"], r["kind"], r["profile"]): r["score"] for r in rows}
    if len(rows) != len(expected) or set(actual) != expected:
        raise ValueError("incomplete or duplicate observations")
    result = {profile: {} for profile in ARMS}
    for kind in KINDS:
        for profile in ARMS:
            batch = [r for r in rows if r["kind"] == kind and r["profile"] == profile]
            stable = Counter(r["id"] for r in batch if r["score"]["passed"])
            result[profile][kind] = dict(
                n=len(batch), stable=sum(n == len(ROUNDS) for n in stable.values()),
                per_round=[sum(r["score"]["passed"] for r in batch if r["round"] == n) for n in ROUNDS],
                totals={k: sum(r["score"][k] for r in batch) for k in batch[0]["score"]})
        pairs_passed = [(actual[n, c["id"], kind, ARMS[0]]["passed"],
                         actual[n, c["id"], kind, ARMS[1]]["passed"]) for c in pairs for n in ROUNDS]
        result.setdefault("paired", {})[kind] = dict(improved=pairs_passed.count((False, True)),
                                                     regressed=pairs_passed.count((True, False)))
    return result


async def run():
    from app.lm.answer_utils import load_answer_config
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.query_process.tuning import PROFILES

    base, variant = (PROFILES[p] for p in ARMS)
    if replace(base, answer32=True) != variant or base.answer32 or base.manual_context:
        raise ValueError("multiple variables or expanded evidence")
    info("verifying frozen pairs and answer code")
    config = load_answer_config()
    collection = load_search_settings().milvus_chunk_collection
    frozen = code_stamp()
    before, pairs, corpus, seal = load_pairs()
    if len(pairs) != 10 or config.temperature != 0:
        raise ValueError("input drift")
    path = OUT / ("fixed_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".json")
    rows, errors = [], []
    report = dict(verified=False, seal=seal, model=config.model, temperature=config.temperature,
                  code=frozen, rounds=len(ROUNDS), profiles=ARMS, rows=rows, errors=errors)
    save(path, report)
    info(f"pairs={len(pairs)} file={path.name}")

    async def one(n, c, k, p):
        key = dict(id=c["id"], profile=p, round=n, kind=k)
        try:
            data = await generate(c, k, p, corpus[c["version"]], collection)
            rows.append({**key, **data})
        except Exception as exc:
            errors.append({**key, **failure(exc)})

    for n in ROUNDS:
        for i, case in enumerate(pairs):
            order = ARMS if (n + i) % 2 else ARMS[::-1]
            await asyncio.gather(*(one(n, case, k, p) for k in KINDS for p in order))
            save(path, report)
            info(f"round={n} completed={len(rows)}/180 errors={len(errors)}")
            if len(errors) >= 3:
                raise RuntimeError("repeated failures")
    if errors or active() != before or frozen != code_stamp():
        raise RuntimeError("incomplete or changed experiment")
    report["summary"] = summarize(rows, pairs)
    report["verified"] = True
    save(path, report)
    info(f"verified file={path.name} paired={report['summary']['paired']}")


if __name__ == "__main__":
    os.environ["ANSWER_LLM_TEMPERATURE"] = "0"
    execute(lambda: asyncio.run(run()))
