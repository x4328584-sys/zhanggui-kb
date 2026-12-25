"""在固定的正例和困难负例小集合中比较两套独立的内存向量索引，不写 Milvus。"""
from dataclasses import replace
import re

from .common import Catalog,developer_cases,LAB,get,save,execute,log,source_key,require
from .fusion import summary
from kb.eval.retrieval_metrics import score_stage


def enhanced(doc):
    text = doc["content"]
    path = doc["metadata"].get("heading_path", [])
    parts = []
    for h in path:
        title = str(h.get("title","")).strip()
        if title and title not in parts and title not in text[:160] and title!=doc["item_name"]:
            parts.append(title)
    return doc["item_name"]+"\n"+(" > ".join(parts)+"\n" if parts else "")+text


def main():
    import torch
    import numpy as np
    from kb.import_process.bge_embeddings import encode_bge_texts
    torch.set_num_threads(5)
    cat = Catalog()
    settings = replace(cat.s,bge_device="cpu",bge_fp16=False,bge_batch_size=1)
    cases = [c for c in developer_cases() if c["id"] in
             ("N02","D03","L03","L04","P01","M06","M03","X03")]
    baseline = {r["id"]:r for r in get(LAB/"fusion.json")["profiles"]["weighted-25"]}
    def keys(c):
        return sorted({source_key(e) for e in baseline[c["id"]]["ranking"]+c["evidence"]})
    docs = cat.documents({k for c in cases for k in keys(c)},["metadata"])
    vectors = {}
    def encode(text):
        if text not in vectors:
            v = encode_bge_texts([text],settings)
            vectors[text] = (np.asarray(v["dense"][0]),v["sparse"][0])
        return vectors[text]
    indices = ({},{})
    changed = 0
    log("CPU 独立索引",len(docs),"切片")
    for i,(k,doc) in enumerate(docs.items(),1):
        original = k[0]+"\n"+doc["content"]
        enriched = enhanced(doc)
        changed += int(original!=enriched)
        for idx,text in zip(indices,(original,enriched)):
            idx[k] = encode(text)
        if i%5==0:
            log("索引构建完成",i,"/",len(docs))
    result = {}
    for c in cases:
        qd,qs = encode(c["question"])
        sample = keys(c)
        gold = {source_key(e) for e in c["evidence"]}
        for name,idx in zip(("original","headings"),indices):
            dense = sorted(sample,key=lambda k:-float(qd@idx[k][0]))
            sparse = sorted(sample,key=lambda k:-sum(v*idx[k][1].get(j,0.) for j,v in qs.items()))
            ranks = sorted(sample,key=lambda k:-(1/(61+dense.index(k))+1/(61+sparse.index(k))))
            items = [docs[k] for k in ranks]
            scored = score_stage(gold,items,5)
            result.setdefault(name,[]).append(dict(id=c["id"],gold_count=len(gold),**scored))
    cat.check()
    totals = {n:summary(rows) for n,rows in result.items()}
    save(LAB/"headings.json",dict(cases=result,summary=totals,documents=len(docs),changed=changed))
    log("标题变化数",changed,"完成",totals)


if __name__=="__main__":
    execute(main)
