"""独立评测进程专用。以已校验的 Dense/Sparse 备份做内存精确搜索，不连接数据库。"""
from collections import Counter
from contextlib import ExitStack, contextmanager
from unittest.mock import patch

import numpy as np
from deploy.recovery.catalog import load_state

from .catalog import info, manifest, read, thin
from .phase28_blind import AUDIT


def ranked(rows, dense, sparse, limits, weights, limit):
    """沿用 P26 本机负载测试的 IP 加权方法，精确枚举与 Milvus ANN 不等价。"""
    if not rows:
        return []
    ds = np.stack([r[1] for r in rows]) @ np.asarray(dense, dtype=np.float32)
    terms = [(int(k), float(v)) for k,v in sparse.items()]
    ss = np.array([sum(s.get(k,0)*v for k,v in terms) for _,_,s in rows])
    combined = Counter()
    for scores, k, weight in zip((ds,ss), limits, weights, strict=True):
        for i in np.argsort(-scores, kind="stable")[:k]:
            if scores is ss and scores[i] <= 0:
                continue
            combined[int(i)] += float(weight*(.5+np.arctan(scores[i])/np.pi))
    return [{"entity":rows[i][0], "distance":score} for i,score in combined.most_common(limit)]


def _vector(doc, dense, sparse):
    vec = np.asarray(dense,dtype=np.float32)
    if vec.shape != (1024,) or not np.isfinite(vec).all():
        raise ValueError("备份向量异常")
    return doc,vec,{int(i):float(w) for i,w in sparse.items()}


class BackupIndex:
    def __init__(self, versions):
        from app.query_process.agent.nodes.node_search_embedding import load_search_settings
        self.collection = load_search_settings().milvus_chunk_collection
        self.items, self.chunks = [], {}
        stamps = read(AUDIT / "summary.json")["manifests"]
        if set(stamps) != {v for v,_,_ in versions}:
            raise RuntimeError("手册版本与本机审计不符")
        for version,name,path in versions:
            data = load_state(version,name,path)
            rows = data["chunks"]
            if (not rows or manifest([thin(c) for c in rows]) != stamps[version]
                    or any(c["item_name"] != name or c["import_version"] != version for c in rows)):
                raise ValueError("备份与已审计手册不一致")
            item = dict(item_id=data["item_id"],item_name=name,metadata={"aliases":data.get("item_aliases") or []})
            self.items.append(_vector(item,data["item_dense_vector"],data["item_sparse_vector"]))
            self.chunks[name] = [
                _vector({**thin(c),"parent_title":c.get("parent_title"),"metadata":thin(c)},
                        c["dense_vector"],c["sparse_vector"]) for c in rows]
        info(f"validated snapshot versions={len(self.items)} chunks={sum(map(len,self.chunks.values()))}")

    def entities(self, client, settings, name, method):
        from app.query_process.dialogue.alignment import normalize_item_entities, TOP_K, EXACT_LIMIT
        from kb.import_process.node_item_name_recognition import normalize_item_name
        text = normalize_item_name(name)
        rows = [r for r,_,_ in self.items if (r["item_name"] == text if method == "exact"
                                                else text in r["metadata"]["aliases"])]
        return normalize_item_entities(rows,name,method)[:TOP_K], len(rows) >= EXACT_LIMIT

    def item_search(self, client, collection, requests, *, limit,ranker_weights,**kwargs):
        return [ranked(self.items,*requests,(limit,limit),ranker_weights,limit)]

    def search(self, client, settings, names, dense, sparse, metric, *, direction):
        from app.query_process.tuning import current_query_tuning
        from app.query_process.agent.nodes.node_search_embedding import normalize_search_hits
        policy = current_query_tuning()
        rows = [row for name in names or self.chunks for row in self.chunks[name]]
        hits = ranked(rows,dense,sparse,policy.candidate_limits,policy.ranker_weights,policy.branch_top_k)
        return normalize_search_hits([hits],self.collection,names,direction=direction)

    def neighbors(self, wanted):
        from app.query_process.manual_context import _key,project_metadata
        for name in {k[1] for k in wanted}:
            for row,_,_ in self.chunks[name]:
                pk = row["pk"]
                doc = {**row, "doc_id":pk, "chunk_id":pk, "collection_name":self.collection,
                       "title":row["file_title"].strip()[:512], "source":"local","source_type":"milvus",
                       "evidence_id":f"milvus:{self.collection}:{pk}", "metadata":project_metadata(row),
                       "context_truncated":False,"text":row["content"].strip(),"content":row["content"].strip()}
                if row["index"] in wanted.get(_key(doc), ()):
                    yield doc

    @contextmanager
    def bind(self):
        """只替换数据库 I/O 和索引检查。模型、意图与手册评分都运行真实代码。"""
        import importlib
        from app.query_process.dialogue import alignment
        from app.query_process import manual_context
        vector = importlib.import_module("app.query_process.agent.nodes.node_search_embedding")
        with ExitStack() as stack:
            for mod,k,fn in (
                (vector.milvus_client,"get_client",lambda settings:self),
                (vector,"inspect_search_collection",lambda *a:"IP"),
                (vector,"search_encoded",self.search),
                (alignment,"inspect_item_collection",lambda *a:"IP"),
                (alignment,"query_item_entities",self.entities),
                (alignment,"build_hybrid_search_requests",lambda d,s,**kwargs:(d,s)),
                (alignment,"hybrid_search",self.item_search),
                (manual_context,"_fetch",self.neighbors),
            ):
                stack.enter_context(patch.object(mod,k,fn))
            yield
