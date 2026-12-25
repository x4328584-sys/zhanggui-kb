"""分支内的两路排名融合。与跨原问题/HyDE 的 node_rrf 分开计算。"""
from pymilvus import AnnSearchRequest, WeightedRanker

from kb.milvus_versions import VersionRegistry
from workflow_logging import log_step, logger


def fuse_hits(dense, sparse, weighted, limit, mode):
    """输入按名次排序的 Milvus hit 列表，不修改来源或在缺口处重复放入候选。"""
    if mode not in ("rank", "protect1", "protect2", "weighted") or type(limit) is not int or limit <= 0:
        raise ValueError("融合参数错误")
    if mode == "weighted":
        return list(weighted[:limit])
    def identity(hit):
        return hit["pk"] if "pk" in hit else hit["id"]
    docs, scores = {}, {}
    for hits in (dense, sparse):
        seen = set()
        for rank, hit in enumerate(hits, 1):
            pk = identity(hit)
            if pk not in seen:
                docs.setdefault(pk, hit)
                scores[pk] = scores.get(pk, 0.) + 1 / (60 + rank)
                seen.add(pk)
    if mode == "rank":
        ids = sorted(docs, key=lambda pk: -scores[pk])[:limit]
        return [dict(docs[pk], id=pk, distance=scores[pk]) for pk in ids]
    # 优先保留原加权顺序，仅用两路缺席的高位切片替换末尾非保留位。
    n = 1 if mode == "protect1" else 2
    pinned = list(dict.fromkeys(identity(h) for i in range(n) for way in (dense, sparse)
                               for h in way[i:i+1]))[:limit]
    order = list(dict.fromkeys(identity(h) for h in weighted))
    spare = [pk for pk in order if pk not in pinned][:limit-len(pinned)]
    chosen = set(pinned + spare)
    ids = [pk for pk in order if pk in chosen] + [pk for pk in pinned if pk not in order]
    docs.update({identity(h):h for h in weighted})
    # 不将原始单路得分与 WeightedRanker 得分混为同一尺度。
    return [dict(docs[pk], id=pk, distance=1/(rank+60)) for rank, pk in enumerate(ids,1)]


@log_step
def branch_search(client, settings, requests, weights, fields, limit, mode, *, audit=False):
    """在同一生效版本和商品过滤条件下读取各路，使用强一致性。"""
    registry = VersionRegistry(settings)
    args = dict(collection_name=settings.milvus_chunk_collection, output_fields=fields,
                consistency_level="Strong", timeout=settings.timeout)
    with registry.search_filter() as active:
        scoped = [AnnSearchRequest(r.data, r.anns_field, r.param, r.limit,
                   expr=f"({r.expr}) and ({active})" if r.expr else active,
                   expr_params=r.expr_params) for r in requests]
        ways = [client.search(**args, data=r.data, anns_field=r.anns_field,
                              search_params=r.param, filter=r.expr, limit=r.limit)[0] for r in scoped]
        weighted = []
        if mode != "rank" or audit:
            weighted = client.hybrid_search(**args, reqs=scoped, ranker=WeightedRanker(*weights, norm_score=True),
                                            limit=limit)[0]
    logger.info("[branch_search] 策略=%s | Dense=%d | Sparse=%d | 加权=%d | 上限=%d",
                mode, len(ways[0]), len(ways[1]), len(weighted), limit)
    if audit:
        return ways[0], ways[1], weighted
    return [fuse_hits(*ways, weighted, limit, mode)]
