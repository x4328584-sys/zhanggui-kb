"""主图与联合负载。只在本机独占压测窗口运行，单份 GPU，随机测试 Bank。"""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import os
import secrets
from time import perf_counter, time
from unittest.mock import patch

from fastapi import FastAPI
import httpx
import uvicorn

from app.customer_memory.engine import Engine
from app.customer_memory import tei
from app.query_process.agent.nodes.node_search_embedding import node_search_embedding
from app.query_process.agent.nodes.node_rerank import node_rerank
from app.query_process.agent.nodes.node_rrf import node_rrf_async
from app.query_process.tuning import use_query_profile
from kb.eval.phase25.common import Catalog, developer_cases, execute, log, require, save
from kb.eval.phase25.runtime import device_setup, gpu_used
from .concurrency import OUT, PoolProbe, compare, stats


@asynccontextmanager
async def callback_server():
    app = FastAPI(docs_url=None,openapi_url=None,redoc_url=None)
    require(len(os.getenv("ZG_TEI_SECRET",""))==64,"缺少本次压测临时口令")
    tei.install(app)
    calls = Counter()

    @app.middleware("http")
    async def count_calls(request, next_call):
        response = await next_call(request)
        kind = {"/internal/embedding/embed":"embed","/internal/reranker/rerank":"rerank"}.get(request.url.path)
        if kind:
            calls[f"{kind}_{response.status_code}"] += 1
        return response

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=8000, access_log=False,
                            proxy_headers=False,log_config=None,lifespan="off"))
    worker = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(15):
            while not server.started:
                if worker.done():
                    raise RuntimeError("临时回调服务未启动")
                await asyncio.sleep(.1)
        yield app.state.tei, calls
    finally:
        server.should_exit = True
        await worker
        await app.state.tei.close()


async def ready(engine):
    async with asyncio.timeout(120):
        for i in range(120):
            try:
                result = await engine.client.get("http://127.0.0.1:8888/health",timeout=2)
                if result.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            if i%15==0:
                log("等待本机 Hindsight 启动")
            await asyncio.sleep(1)
        raise TimeoutError()


async def combined(pool=None,calls=None,*,profile="p25-subject",search_fn=node_search_embedding,pairs=10):
    require(type(pairs) is int and 1<=pairs<=32,"并发请求对数超出本次测试范围")
    import torch
    engine = Engine()
    scope = secrets.token_hex(32)
    bank = engine.bank(scope)
    created = False
    result = {}
    try:
        await ready(engine)
        facts = [("usage_env","客户家的客厅面积为45平方米。"),
                 ("owned_item","客户在用华为显示器 B3-241H。"),
                 ("buying_pref","客户选购家电时偏好静音产品。")]
        ids = [secrets.token_hex(32) for _ in facts]
        # Bank 由本次随机标识创建，测试进程从不枚举其他 Bank。
        created = True
        for i,(cat,text) in enumerate(facts):
            log("准备合成数据",i+1,len(facts))
            await engine.retain(dict(scope=scope,_id=ids[i],fact_text=text,category=cat,created=time()))
        check = await engine.recall(scope,"我家的客厅有多大？")
        require(ids[0] in check, "合成记忆未召回")
        question = next(c for c in developer_cases() if c["id"]=="M01")
        if pool is not None:
            calls.clear()
            pool.peak = pool.inflight
            rejected, timeout = pool.rejected, pool.timeouts
            merged = pool.merged
            torch.cuda.reset_peak_memory_stats()
        samples = []
        async def sample():
            while True:
                samples.append(await asyncio.to_thread(gpu_used))
                await asyncio.sleep(.25)
        async def product(product_start):
            state = dict(rewritten_query=question["question"],item_names=question["item_names"],
                         query_execution_mode="live",retrieval_plan={"enabled_directions":["question_vector"],
                         "branch_top_k":8,"rrf_k":60,"rrf_top_k":10,"rerank_max_top_k":10})
            with use_query_profile(profile):
                hit = await asyncio.to_thread(search_fn,state)
                state.update(hit)
                state.update(await node_rrf_async(state))
                final = await asyncio.to_thread(node_rerank,state)
            found = {(d.get("item_name"),d.get("source_chunk_id")) for d in final["reranked_docs"]}
            target = {(d["item_name"],d["source_chunk_id"]) for d in question["evidence"]}
            return (bool(hit["query_dense_vector"] and hit["query_sparse_vector"]
                         and any(n in question["item_names"] for n,_ in found)),
                    bool(target and target <= found),round(1000*(perf_counter()-product_start),2))
        async def pair(i):
            start = perf_counter()
            async def recall():
                docs = await engine.recall(scope,f"我家的客厅面积是多少平方米？第{i+1}次查询")
                return ids[0] in docs,round(1000*(perf_counter()-start),2)
            memory, search = await asyncio.gather(recall(), product(start),return_exceptions=True)
            ok,ms = memory if isinstance(memory,tuple) else (False,None)
            hit,gold,product_ms = search if isinstance(search,tuple) else (False,False,None)
            return dict(recall=ok,product=hit,gold=gold,recall_ms=ms,product_ms=product_ms,
                        error=[type(t).__name__ for t in (memory,search) if isinstance(t,Exception)])
        responses = Counter()
        async def response_status(response):
            if response.request.url.path.endswith("/memories/recall"):
                responses[response.status_code] += 1
        engine.client.event_hooks["response"].append(response_status)
        log("开始并发 Recall 与商品混合检索和重排，配对数",pairs)
        probe = asyncio.create_task(sample())
        started = perf_counter()
        try:
            async with asyncio.timeout(300 if pool is None else 90):
                rows = await asyncio.gather(*(pair(i) for i in range(pairs)))
        finally:
            probe.cancel()
            await asyncio.gather(probe,return_exceptions=True)
        result.update(seconds=round(perf_counter()-started,3),profile=profile,pairs=pairs,
                      recall_http=dict(responses),recall=sum(r["recall"] for r in rows),
                      gold=sum(r["gold"] for r in rows),
                      product_ms=stats([r["product_ms"] for r in rows if r["product_ms"] is not None]),
                      product=sum(r["product"] for r in rows),both=sum(r["product"] and r["recall"] for r in rows),
                      product_device="cpu" if pool is None else "cuda",
                      recall_ms=stats([r["recall_ms"] for r in rows if r["recall_ms"] is not None]),
                      board_peak_mib=max(samples) if samples else await asyncio.to_thread(gpu_used),
                      samples=len(samples),rows=rows)
        if pool is not None:
            # 上层 Recall 到期后，已提交的 GPU 任务仍可能运行。分开计算请求用时和收尾用时。
            if pairs>10:
                async with asyncio.timeout(45):
                    while True:
                        before = calls.copy()
                        await asyncio.sleep(.5)
                        if not pool.inflight and before==calls:
                            break
                result["drain_seconds"]=round(perf_counter()-started-result["seconds"],3)
            result.update(callback_status=dict(calls),peak_inflight=pool.peak,
                          merged_queries=pool.merged-merged, merge_limit=pool.merge_limit,
                          rejected=pool.rejected-rejected,timeouts=pool.timeouts-timeout,
                          allocated_peak_mib=round(torch.cuda.max_memory_allocated()/2**20,2),
                          reserved_peak_mib=round(torch.cuda.max_memory_reserved()/2**20,2))
    finally:
        try:
            if created:
                deleted = await engine.client.delete(bank)
                require(deleted.status_code in (200,204,404),"随机测试 Bank 清理失败")
                result["bank_deleted"] = True
                log("随机测试 Bank 清理状态",deleted.status_code)
        finally:
            await engine.client.aclose()
    return result


async def batches():
    import numpy as np
    texts = ["客户希望选择一台安静的显示器，位置是书房。"]*10
    times = {}
    vectors = {}
    for n in (1,16):
        with patch.dict(os.environ,ZG_TEI_BATCH_SIZE=str(n)):
            samples = []
            for i in range(4):
                start = perf_counter()
                out = await asyncio.to_thread(tei.embed,texts)
                if i:
                    samples.append((perf_counter()-start)*1000)
            vectors[n] = np.asarray(out)
            times[str(n)] = stats(samples)
    sim = np.sum(vectors[1]*vectors[16],axis=1)/(
        np.linalg.norm(vectors[1],axis=1)*np.linalg.norm(vectors[16],axis=1))
    return dict(ms=times,min_cosine=round(float(sim.min()),6))


async def main():
    from app.lm.reranker_utils import score_pairs,load_reranker_config
    from kb.import_process.bge_embeddings import encode_bge_texts
    device_setup("cuda")
    loop = asyncio.get_running_loop()
    pool = PoolProbe()
    loop.set_default_executor(pool)
    path = OUT / "mixed.json"
    profile = OUT / "concurrency.json"
    require(not path.exists() and not profile.exists(),"请勿覆盖历史实验")
    cat = Catalog()
    log("预热单份模型")
    encode_bge_texts(["设备预热"],cat.s)
    score_pairs("设备预热",["内部预热"],load_reranker_config())
    batch = await batches()
    log("十条 Dense 结果最低余弦",batch["min_cosine"])
    async with callback_server() as (inference,calls):
        data = await compare(pool,profile)
        joined = await combined(inference,calls)
        joined["batch"]=batch
        save(path,joined)
        log("联合成功数",joined["both"],"回调状态",joined["callback_status"],"最大在途",joined["peak_inflight"])
    cat.check()
    require(joined["both"]==10 and not joined["timeouts"] and not joined["rejected"]
            and all(joined["callback_status"].get(k,0)>0 for k in ("embed_200","rerank_200"))
            and not (set(joined["callback_status"])-{"embed_200","rerank_200"})
            and batch["min_cosine"]>.99 and all(not g["errors"] for g in data["groups"].values()),
            "联合验收未通过，请检查汇总")


if __name__=="__main__":
    execute(lambda:asyncio.run(main()))
