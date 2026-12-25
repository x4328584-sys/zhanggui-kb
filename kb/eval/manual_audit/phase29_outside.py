"""P29 仅诊断历史未入池的 7 个标注来源，不对线上索引写入。"""
from dataclasses import replace
from contextlib import redirect_stderr
import io
import os

from kb.eval.phase25.common import save
from . import phase29_diag as diag
from .catalog import active, info, execute
from .compare import canonical

OUT = diag.BASE/"p29_gate_20261219"


def missing():
    before,frozen,src,docs,lookup,_ = diag.catalog()
    idx = diag.make_index(docs.values())
    old = {c["id"]:c for c in diag.developer_cases()}
    first = {}
    for d in docs.values():
        key = diag.ctx._key(d)
        first[key] = min(first.get(key,10**9),d["metadata"]["index"])
    targets=[]
    with diag.use_query_profile(diag.NEW):
        for group,code,pool,ids,gold,prior,case in diag.records(src,lookup,frozen):
            if not gold-set(pool):
                continue
            primary=diag.answer._select_primary_documents(dict(original_query="历史单问题",
                rewritten_query="历史单问题",reranked_docs=[docs[k] for k in ids],item_names=[]))
            final,_=diag.diagnose(primary,idx,gold)
            for k in sorted(gold-set(pool)-{d["pk"] for d in final}):
                d=docs[k]
                terms=next(g["terms"] for g in case["gold"] if g["chunk"]==d["source_chunk_id"]) if case else [
                    g["quote"] for g in old[code]["evidence"] if diag.source_key(g)==diag.source_key(d)]
                follow=d["metadata"]["index"]>first[diag.ctx._key(d)]
                entry=dict(group=group,code=code,index=d["metadata"]["index"],following=follow,
                           missing_heading=bool(diag.classify(d)["leaf_not_shown"]),
                           anchors_in_body=bool(terms and all(canonical(t) in canonical(d["text"]) for t in terms)))
                q=case["query"] if case else old[code]["question"]
                names=[case["item"]] if case else old[code]["item_names"]
                targets.append((entry,q,names,k,pool,src[k],d))
    if len(targets)!=7 or sum(t[0]["group"]=="dev24" for t in targets)!=4:
        raise ValueError("historical targets changed")
    return before,targets


def ranks(hits):
    return {int(h.get("id",h.get("pk",h.get("entity",{}).get("pk")))):pos for pos,h in enumerate(hits,1)}


def inspect_pool(record,pk,old,dense,sparse,merged):
    d,s,m = ranks(dense),ranks(sparse),ranks(merged)
    record.update(dense_rank=d.get(pk),sparse_rank=s.get(pk),weighted_rank=m.get(pk),
                  same_pool=set(m)==set(old),same_order=list(m)==old,
                  hyde_enabled=False,rrf_input=len(merged),rrf_limit=10)
    record["stage"]=("replay_retained" if pk in m else
                     "both_missed" if pk not in d and pk not in s else "weighted_cut")
    return record


def qualify(row):
    # 保守处理，候选不一致时不把本次的双路观测归于旧记录。
    structural=row["missing_heading"] and row["following"]
    dual=row["stage"]=="both_missed"
    upper=structural and (not row["same_pool"] or dual)
    eligible=(structural and row["same_pool"] and dual and row["anchors_in_body"]
              and row["size_ok"] and row["intact"])
    return dict(missing_heading_upper=upper,vector_recipe_candidate=eligible)


def measure(client,settings,metric,targets):
    from pymilvus import WeightedRanker
    from kb.import_process.bge_embeddings import encode_bge_text,load_bge_model
    from kb.milvus_client import build_hybrid_search_requests
    from kb.milvus_versions import version_filter
    from app.query_process.manual_tables import _tokenizer
    from app.lm.reranker_utils import load_reranker_config
    from app.query_process.tuning import PROFILES
    import numpy as np

    rankconfig=load_reranker_config()
    rtok=_tokenizer(str((diag.ROOT/rankconfig.model_path/"tokenizer.json").resolve()))
    tok=load_bge_model(settings.bge_model_path,settings.bge_device,False).tokenizer
    chunk_cfg=replace(settings,bge_max_length=settings.bge_chunk_max_length)
    with_order=sorted(active(),key=lambda v:v[1])
    expr_all=" or ".join("("+version_filter(n,v)+")" for v,n,_ in with_order)
    all_rows=[]
    for row,q,names,k,old,raw,doc in targets:
        policy=PROFILES["p26-subject" if row["group"]=="dev24" else "p2-guard5"]
        dn,sn=policy.candidate_limits
        assert policy.branch_top_k==8 and policy.rrf_top_k==10
        assert names==[] or names==[doc["item_name"]]
        expr=version_filter(doc["item_name"],raw["import_version"]) if names else expr_all
        qd,qs=encode_bge_text(q,settings)
        reqs=build_hybrid_search_requests(qd,qs,dense_params={"metric_type":metric},
                sparse_params={"metric_type":"IP"},expr=expr,limit=8,dense_limit=dn,sparse_limit=sn)
        args=dict(collection_name=settings.milvus_chunk_collection,output_fields=["pk","item_name"],
                  consistency_level="Strong",timeout=settings.timeout)
        dense,sparse=[client.search(**args,data=r.data,anns_field=r.anns_field,
                       search_params=r.param,filter=r.expr,limit=r.limit)[0] for r in reqs]
        merged=client.hybrid_search(**args,reqs=reqs,ranker=WeightedRanker(*policy.ranker_weights,
                                     norm_score=True),limit=8)[0]
        inspect_pool(row,k,old,dense,sparse,merged)
        # 保持 ANN 限额与权重完全相同，仅查阅第 8 名之后的融合顺序。
        deep=client.hybrid_search(**args,reqs=reqs,ranker=WeightedRanker(*policy.ranker_weights,
                                 norm_score=True),limit=dn+sn)[0]
        extended=ranks(deep)
        row.update(weighted_extended_rank=extended.get(k),extended_count=len(extended),
            same_head=list(extended)[:8]==list(ranks(merged)),
            same_union=set(extended)==set(ranks(dense))|set(ranks(sparse)))
        if not row["same_head"] or (k in extended)!=(k in ranks(dense) or k in ranks(sparse)):
            row["stage"]="unstable"
            row["same_pool"]=False
        row.update(dense_k=dn,sparse_k=sn,scope="single" if names else "all")
        remote=client.query(settings.milvus_chunk_collection,filter=f"pk == {int(k)}",
              output_fields=["content","source_chunk_id","metadata","item_name"],
              consistency_level="Strong",timeout=settings.timeout)
        if (len(remote)!=1 or remote[0]["content"]!=raw["content"] or remote[0]["item_name"]!=raw["item_name"]
                or remote[0]["source_chunk_id"]!=raw["source_chunk_id"]
                or remote[0]["metadata"]["import_version"]!=raw["import_version"]):
            raise RuntimeError("remote source mismatch")
        base=doc["item_name"]+"\n"+raw["content"]
        headings=doc["metadata"].get("headings",[])
        path=" > ".join(headings[-2:])
        alt=doc["item_name"]+"\n"+path+"\n"+raw["content"]
        bge_len=len(tok(base,truncation=False)["input_ids"])
        path_len=len(tok(alt,truncation=False)["input_ids"])
        rrlen=len(rtok.encode(q,doc["title"].strip()+"\n"+doc["text"]).ids)
        row.update(bge_tokens=bge_len,heading_tokens=path_len,reranker_tokens=rrlen,
            size_ok=max(path_len,bge_len)<=settings.bge_chunk_max_length and rrlen<=rankconfig.max_length,
            intact=not raw.get("repair_part_count") and not doc.get("context_truncated")
                   and len(doc["text"])<=diag.SINGLE and not raw.get("oversized"))
        # 单片换文后的分数只与固定第 K 名对比，不能代表全量重建后的相对排名。
        def scores(text):
            x,y=encode_bge_text(text,chunk_cfg)
            dense_sim=float(np.dot(qd,x))
            if metric=="COSINE":
                dense_sim/=float(np.linalg.norm(qd)*np.linalg.norm(x))
            elif metric!="IP":
                raise ValueError("unsupported metric")
            sparse_ip=sum(float(w)*float(y.get(i,0)) for i,w in qs.items())
            return dict(dense=round(dense_sim,6),sparse=round(sparse_ip,6))
        row["floor"]={name:round(float(hits[-1]["distance"]),6) if len(hits)==limit else None
                      for name,hits,limit in (("dense",dense,dn),("sparse",sparse,sn))}
        if row["missing_heading"] and path and max(path_len,bge_len)<=settings.bge_chunk_max_length:
            row["stored_scores"]={}
            for req in reqs:
                isolated=client.search(**args,data=req.data,anns_field=req.anns_field,
                    search_params=req.param,filter=f"pk == {int(k)}",limit=1)[0]
                row["stored_scores"][req.anns_field]=round(float(isolated[0]["distance"]),6) if isolated else None
            row.update(raw_scores=scores(base),path_scores=scores(alt))
            row["projected_crossing"]=[n for n,x in row["floor"].items()
                    if x is not None and row["raw_scores"][n]<x<row["path_scores"][n]]
        row.update(qualify(row))
        all_rows.append(row)
        info(f"outside progress={len(all_rows)}/7 scope={row['scope']} stage={row['stage']}")
    return all_rows


def run():
    os.environ.update(OMP_NUM_THREADS="4",MKL_NUM_THREADS="4",CUDA_VISIBLE_DEVICES="",HF_HUB_OFFLINE="1")
    from kb.milvus_client import milvus_client
    from app.query_process.agent.nodes.node_search_embedding import load_search_settings,inspect_search_collection
    import torch
    torch.set_num_threads(4)
    start,targets=missing()
    cfg=replace(load_search_settings(),bge_device="cpu",bge_fp16=False,bge_batch_size=1)
    client=milvus_client.get_client(cfg)
    try:
        metric=inspect_search_collection(client,cfg,cfg.embedding_dimension)
        info("outside cpu queries=7")
        with redirect_stderr(io.StringIO()):
            rows=measure(client,cfg,metric,targets)
        if active()!=start:
            raise RuntimeError("version drift")
        out=dict(verified=True,metric=metric,device="cpu",rows=rows,upper=sum(r["missing_heading_upper"] for r in rows),
                 b_count=sum(r["vector_recipe_candidate"] for r in rows))
        save(OUT/"outside_verified.json",out)
        info("saved outside_verified.json")
    finally:
        milvus_client.close()


if __name__=="__main__":
    execute(run)
