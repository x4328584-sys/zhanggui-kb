"""Run only the new answer-context code on 24 + 50 previously selected source lists."""
import argparse
import json
from pathlib import Path

from kb.eval.manual_audit.catalog import active, backup, execute, info, manifest
from kb.eval.manual_audit.validation import BASE, NEW, load_suite, pack
from kb.eval.manual_audit.validate_answers import restore


def check(audit,out):
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings
    from app.query_process.agent.nodes.node_answer_output import select_answer_documents
    from app.query_process.tuning import use_query_profile
    from kb.eval.retrieval_data import source_key
    from kb.eval.phase25.answers import references, developer_cases
    from kb.milvus_client import milvus_client
    before, cases, catalog = load_suite(audit,True)
    manifests = json.loads((audit/"summary.json").read_text(encoding="utf8"))["manifests"]
    collection = load_search_settings().milvus_chunk_collection
    report = {}
    try:
        def run_case(q,items,keys,source):
            options = [dict(pk=k,score=.5) for k in keys]
            docs = {}
            for profile in (BASE,NEW):
                with use_query_profile(profile):
                    s = dict(original_query=q,rewritten_query=q,item_names=items,
                             reranked_docs=restore(options,source,profile,collection))
                    docs[profile] = select_answer_documents(s)
            for d in docs[NEW]:
                c = source[d["pk"]]
                if (source_key(c)!=source_key(d) or c["import_version"]!=d["import_version"]
                    or not c["content"].strip().startswith(d["text"])):
                    raise RuntimeError("source mismatch")
            originals = [(d["evidence_id"],d["text"]) for d in docs[BASE]]
            trial = [(d["evidence_id"],d["text"]) for d in docs[NEW]]
            if originals != trial[:len(originals)] or len(trial)!=len(set(t[0] for t in trial)):
                raise RuntimeError("changed evidence order or body")
            return docs

        dev = []
        ref = json.loads((audit/"retrieval.json").read_text(encoding="utf8"))
        for case, row in zip(cases,ref["results"],strict=True):
            if case["id"]!=row["id"]:
                raise ValueError("incorrect order")
            source = catalog[case["version"]]
            docs = run_case(case["query"],[case["item"]],[int(h["pk"]) for h in row["context"]],source)
            dev.append(dict(id=case["id"],**{k:pack(docs[k],case,source) for k in docs}))
        report["dev24"]=dev
        info(f"context development={len(dev)}")

        refs,_ = references()
        names = {c["item_name"] for r in refs.values() for c in r["rerank"]["ranking"]}
        source,lookup = {},{}
        for version,name,path in before:
            if name not in names:
                continue
            chunks = backup(path)
            if manifest(chunks)!=manifests[version]:
                raise RuntimeError("backup drift")
            for c in chunks:
                if source_key(c) in lookup:
                    raise RuntimeError("ambiguous source")
                lookup[source_key(c)] = c["pk"]
                source[c["pk"]] = c

        legacy = []
        for case in developer_cases():
            ranking = refs[case["id"]]["rerank"]["ranking"]
            keys = [lookup[source_key(h)] for h in ranking]
            docs = run_case(case["question"],case["item_names"],keys,source)
            gold = {source_key(e) for e in case["evidence"]}
            row = dict(id=case["id"])
            for arm,items in docs.items():
                row[arm] = dict(complete=(gold<={source_key(d) for d in items}) if gold else None,
                                count=len(items),titles=sum(bool(d.get("section_path")) for d in items))
            legacy.append(row)
        report["legacy50"]=legacy
        if before!=active():
            raise RuntimeError("version drift")
        (out/"context_checks.json").write_text(json.dumps(report,indent=2),encoding="utf8")
        info(f"context legacy={len(legacy)} output={out.name}")
    finally:
        milvus_client.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--audit",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    check(args.audit,args.output)


if __name__=="__main__":
    execute(main)
