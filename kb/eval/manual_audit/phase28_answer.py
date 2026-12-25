"""冻结旧 P27 证据，离线核对 P28 模型阅读视图。无模型调用、无服务连接。"""
import argparse
from copy import deepcopy
import json
from pathlib import Path

from .catalog import execute, info
from .validate_answers import restore
from .validation import LOCK, NEW, load_suite, pack

OLD, CANDIDATE = NEW, "p28-answer"


def frozen_docs(case, row, source):
    """按封存的最终顺序直接读取本地备份，核对原文、章节、长度、来源及邻片数。"""
    selected = {int(v["pk"]) for v in row["kept"]}
    docs = restore([dict(pk=k,score=0.) for k in row["ids"]],source,OLD,"offline")
    remain = 24000 - sum(len(d["text"]) for d in docs)
    for doc in docs:
        titles = doc["metadata"].get("headings",[])
        label = " > ".join(titles)
        if (label and titles[-1] not in doc["text"]
                and len(label)<=min(512,remain,8000-len(doc["text"]))):
            doc["section_path"] = label
            remain -= len(label)
        if doc["pk"] not in selected:
            doc["neighbor_of"] = "seed"
    if any(row[k]!=v for k,v in pack(docs,case,source).items()):
        raise ValueError("冻结证据有变化")
    return docs


def compare(root, path):
    from app.query_process.agent.nodes.node_answer_output import build_answer_prompt
    from app.query_process.tuning import use_query_profile
    from app.query_process.agent.prompts.manual_reading import _PICTURE
    from .compare import canonical
    _,cases,catalog = load_suite(root/"chunk_audit_20261215")
    old = json.loads((root/"p27_20261215/independent.json").read_text(encoding="utf8"))
    if not old["verified"] or old["seal"]!=LOCK:
        raise ValueError("旧证据批次不符")
    if path.exists():
        raise FileExistsError("不覆盖原结果")
    results = []
    for c,row in zip(cases,old["results"],strict=True):
        if row["id"]!=c["id"]:
            raise ValueError("题号不符")
        docs = frozen_docs(c,row[OLD],catalog[c["version"]])
        if not docs:
            results.append({"id":c["id"],"docs":0})
            continue
        state = dict(original_query=c["query"],rewritten_query=c["query"],item_names=[c["item"]])
        original = deepcopy(docs)
        result = dict(id=c["id"],docs=len(docs),images=0,tables=0,anchors=0)
        views = []
        for profile in (OLD,CANDIDATE):
            with use_query_profile(profile):
                messages = build_answer_prompt(state,docs)
            views.append(json.loads(messages[1]["content"]))
            result[profile] = sum(len(m["content"]) for m in messages)
        if original!=docs:
            raise RuntimeError("原始证据被修改")
        a,b = views
        result["chains"] = len(b["reading_sequences"])
        for doc,raw,view in zip(docs,a["documents"],b["documents"],strict=True):
            if any(raw[k]!=view[k] for k in raw if k!="text") or raw["text"]!=doc["text"]:
                raise RuntimeError("来源编号或正文错位")
            text = view["text"]
            captions = _PICTURE.findall(raw["text"])
            if any(cap not in text for cap in captions) or len(text)>len(raw["text"]):
                raise RuntimeError("图注丢失或超出预算")
            result["images"] += len(captions)
            result["tables"] += int("【表格】" in text)
            for gold in c["gold"]:
                if doc["source_chunk_id"]==gold["chunk"]:
                    for term in gold["terms"]:
                        if canonical(term) in canonical(raw["text"]):
                            if canonical(term) not in canonical(text):
                                raise RuntimeError("原本可见的证据短语缺失")
                            result["anchors"] += 1
        results.append(result)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf8") as f:
        json.dump(dict(seal=LOCK,results=results),f,ensure_ascii=False,indent=2)
    info(f"reading views={len(results)} results={path.name}")


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path",type=Path)
    args = parser.parse_args()
    execute(lambda: compare(Path("outputs/retrieval_eval"),args.path))
