"""Generate and grade paired answers. No chat history, no customer data, no answer text persisted."""
import argparse
import asyncio
import json
import os
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

from kb.eval.manual_audit.catalog import active, execute, info
from kb.eval.manual_audit.validation import BASE, LOCK, NEW, load_suite, pack


def restore(kept, source, profile, collection):
    from app.query_process.manual_context import project_metadata
    docs = []
    for row in kept:
        pk = int(row["pk"])
        c = source[pk]
        doc = dict(pk=pk,doc_id=pk,chunk_id=pk,import_version=c["import_version"],item_name=c["item_name"],
                   source_chunk_id=c["source_chunk_id"],collection_name=collection,source_type="milvus",
                   source="local",score=row["score"],rerank_score=row["score"],title=c["file_title"],
                   file_title=c["file_title"],evidence_id=f"milvus:{collection}:{pk}",text=c["content"].strip(),
                   content=c["content"])
        if profile==NEW:
            doc["metadata"] = project_metadata(c)
        docs.append(doc)
    return docs


async def one(case,row,profile,source,collection):
    from app.query_process.agent.nodes.node_answer_output import node_answer_output
    from app.query_process.tuning import use_query_profile
    from kb.query_process.context import QueryContext
    from kb.eval.phase25.answers import judge
    picked = restore(row["kept"],source,profile,collection)
    question = case["query"]
    state = dict(original_query=question,rewritten_query=question,item_names=[case["item"]],
                 chat_history=[],reranked_docs=picked,is_stream=False)
    ctx = QueryContext(history_store=None,defer_answer_persistence=True,allow_web_search=False)
    with use_query_profile(profile):
        result = await node_answer_output(state,SimpleNamespace(context=ctx))
    docs = result["context_chunks"]
    actual = pack(docs,case,source)
    if result["history_assistant_saved"] or any(actual[k]!=row[k] for k in actual):
        raise RuntimeError("evidence or persistence mismatch")
    if [d["evidence_id"] for d in docs] != [c["evidence_id"] for c in result["answer_citations"]]:
        raise RuntimeError("citation order changed")
    # Only the judge receives references. Pass the same heading scope that the answer model could see.
    grade_docs = [{**d,"text":(d.get("section_path","")+"\n"+d["text"]).strip()} for d in docs]
    refs = [{"quote":" / ".join([g["heading"],*g["terms"]]).strip(" /")} for g in case["gold"]]
    rating = await judge(dict(question=question,evidence=refs),{**result,"context_chunks":grade_docs})
    return dict(status=result["answer_status"],sources=len(docs),**rating)


async def run(audit,out,follow):
    os.environ["ANSWER_LLM_TEMPERATURE"]="0"
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.lm.answer_utils import load_answer_config
    from kb.milvus_client import milvus_client
    before,cases,catalog = load_suite(audit)
    collection = load_search_settings().milvus_chunk_collection
    path = out/"answers.json"
    report = dict(seal=LOCK,verified=False,model=load_answer_config().model,results=[])
    if path.exists():
        report = json.loads(path.read_text(encoding="utf8"))
        if report["seal"]!=LOCK:
            raise ValueError("old suite results")
    def save():
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
        tmp.replace(path)
    started = monotonic()
    try:
        for i,case in enumerate(cases):
            while True:
                retrieval = json.loads((out/"independent.json").read_text(encoding="utf8"))
                if retrieval["seal"]!=LOCK:
                    raise RuntimeError("invalid seal")
                if len(retrieval["results"])>i and (i<len(cases)-1 or retrieval["verified"]):
                    break
                if not follow or monotonic()-started>1200:
                    raise RuntimeError("incomplete input")
                await asyncio.sleep(2)
            row = retrieval["results"][i]
            if row["id"]!=case["id"]:
                raise RuntimeError("incorrect order")
            if i<len(report["results"]):
                if report["results"][i]["id"]!=case["id"]:
                    raise RuntimeError("incorrect output order")
                continue
            results = await asyncio.gather(*(one(case,row[p],p,catalog[case["version"]],collection)
                                            for p in (BASE,NEW)))
            report["results"].append(dict(id=case["id"],**dict(zip((BASE,NEW),results))))
            save()
            info(f"paired answer checks={i+1}/{len(cases)}")
        if active()!=before:
            raise RuntimeError("version drift")
        report["verified"]=True
        save()
    finally:
        milvus_client.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--audit",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--follow",action="store_true")
    args=parser.parse_args()
    asyncio.run(run(args.audit,args.output,args.follow))


if __name__=="__main__":
    execute(main)
