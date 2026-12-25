"""六题七个历史标注，统一 P26 50/25 + HyDE，不改变原问题和限定范围。"""
from collections import defaultdict
from datetime import datetime
import os

from app.query_process.tuning import PROFILES,use_query_profile
from app.query_process.agent.nodes.node_search_embedding import perform_embedding_search,load_search_settings
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde
from app.query_process.agent.nodes.node_rrf import node_rrf
from app.query_process.agent.nodes.node_rerank import node_rerank
from kb.eval.phase25.common import save
from .phase29_outside import missing
from .catalog import active,execute,info,ROOT


def run():
    from kb.milvus_client import milvus_client
    import torch
    if torch.cuda.mem_get_info()[0]<3000*2**20:
        raise RuntimeError("GPU headroom")
    before,targets=missing()
    groups=defaultdict(list)
    for meta,q,names,pk,_,raw,doc in targets:
        groups[(q,tuple(names))].append((meta,pk,raw))
    rows=[]
    policy=PROFILES["p26-subject"]
    if (policy.candidate_limits,policy.branch_top_k,policy.rrf_top_k)!=((50,25),8,10):
        raise ValueError("policy drift")
    settings=load_search_settings()
    plan=dict(enabled_directions=["question_vector","hyde_vector"],rrf_k=60,rrf_top_k=10,
              rrf_weights={"question_vector":1.,"hyde_vector":1.})
    with use_query_profile("p26-subject"):
        try:
            for (q,scope),entries in groups.items():
                names=list(scope)
                state=dict(original_query=q,rewritten_query=q,item_names=names,retrieval_plan=plan,
                           query_execution_mode="live")
                first=perform_embedding_search(q,names,settings)["chunks"]
                hypo=node_search_embedding_hyde(state)
                if hypo["retrieval_results"]["hyde_vector"]["status"]!="complete":
                    raise RuntimeError("HyDE unavailable")
                second=hypo["hyde_embedding_chunks"]
                pool=node_rrf(dict(state,embedding_chunks=first,hyde_embedding_chunks=second))["rrf_chunks"]
                kept=node_rerank(dict(state,rrf_chunks=pool))["reranked_docs"]
                for meta,pk,raw in entries:
                    record={k:meta[k] for k in ("group","code","index")}
                    for label,data in zip(("original","hyde","rrf","rerank"),(first,second,pool,kept)):
                        if any(scope and d["item_name"] not in scope for d in data):
                            raise ValueError("scope drift")
                        ids=[d["pk"] for d in data]
                        record[label]=ids.index(pk)+1 if pk in ids else None
                        if pk in ids and data[ids.index(pk)]["source_chunk_id"]!=raw["source_chunk_id"]:
                            raise ValueError("source mismatch")
                    rows.append(record)
                info(f"progress={len(rows)}/7")
        finally:
            milvus_client.close()
    if before!=active() or len(rows)!=7 or len(groups)!=6:
        raise RuntimeError("catalog drift")
    counts={k:sum(bool(r[k]) for r in rows) for k in ("original","hyde","rrf","rerank")}
    save(ROOT/"outputs/retrieval_eval/p30_20261219"/("dual_"+datetime.now().strftime("%H%M%S")+".json"),
         dict(config="p26-subject",questions=len(groups),rows=rows,counts=counts))
    info(f"verified {counts}")


if __name__=="__main__":
    os.environ.update(BGE_M3_DEVICE="cuda:0",RERANKER_DEVICE="cuda:0",BGE_M3_USE_FP16="true",
                      RERANKER_USE_FP16="true",RERANKER_BATCH_SIZE="2")
    execute(run)
