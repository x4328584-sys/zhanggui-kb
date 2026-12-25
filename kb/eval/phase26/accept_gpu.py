"""共享服务一次性同卡验收。只读商品库，只创建和删除本次合成 Bank。"""
import asyncio
from collections import Counter
from datetime import datetime
import os
from pathlib import Path
import traceback
from time import perf_counter

import httpx

from .mixed import combined
from kb.eval.phase25.common import LAB, Catalog, developer_cases, require, save, log
from kb.eval.phase25.runtime import gpu_used
from app.query_process.agent.nodes.node_search_embedding import node_search_embedding

PROFILE = "p26-subject"


def backup_runner():
    """离线仅测模型负载。对同版本 M01 手册做本地双路精确打分，不计入 Milvus 准入。"""
    import numpy as np
    from deploy.recovery.catalog import PRIVATE, ROOT, digest, read
    from app.query_process.agent.nodes.node_search_embedding import (
        normalize_search_hits, load_search_settings, encode_bge_texts)
    from app.query_process.tuning import current_query_tuning
    q = next(c for c in developer_cases() if c["id"]=="M01")
    settings = load_search_settings()
    for meta in read(PRIVATE/"verified.json")["documents"]:
        path = (ROOT / meta["backup"]).resolve()
        if path.name != "chunks.json":
            continue
        require(path.is_relative_to(ROOT/"outputs") and digest(path)==meta["sha256"],"备份校验失败")
        chunks = read(path)["chunks"]
        if chunks[0]["item_name"] in q["item_names"]:
            break
    else:
        raise ValueError("缺少测试手册")
    require(all(c["item_name"] in q["item_names"] and c["import_version"]==meta["version"]
                for c in chunks),"备份版本不一致")
    dense = np.array([c["dense_vector"] for c in chunks],dtype=np.float32)
    sparse = [{int(i):float(v) for i,v in c["sparse_vector"].items()} for c in chunks]
    def search(state):
        cfg = current_query_tuning()
        vec = encode_bge_texts([state["rewritten_query"]], settings)
        d,s = vec["dense"][0],vec["sparse"][0]
        ds = dense @ np.asarray(d, dtype=np.float32)
        ss = np.array([sum(row.get(int(k),0)*v for k,v in s.items()) for row in sparse])
        scores = Counter()
        for values,k,w in zip((ds,ss),cfg.candidate_limits,cfg.ranker_weights):
            for idx in np.argsort(-values)[:k]:
                if values is ss and values[idx]<=0:
                    continue
                scores[int(idx)] += float(w*(.5+np.arctan(values[idx])/np.pi))
        hits = [{"entity":chunks[i],"distance":score} for i,score in scores.most_common(cfg.branch_top_k)]
        rows = normalize_search_hits([hits],"offline_backup",q["item_names"])
        return dict(embedding_chunks=rows, query_dense_vector=d,query_sparse_vector=s)
    log("[gpu-check] 本地备份模式，切片数",len(chunks))
    return search


def devices():
    import torch
    from kb.import_process import bge_embeddings as bge
    from kb.import_process.item_services import load_item_config
    from app.lm import reranker_utils as rr
    from app.lm.gpu_gate import inference_lock, gpu_turns
    cfg = load_item_config()
    require(bge._inference_lock is rr._inference_lock is inference_lock,"未共享推理锁")
    with inference_lock:
        model = bge.load_bge_model(cfg.bge_model_path,cfg.bge_device,cfg.bge_fp16)
        _,rank,device = rr.load_reranker_model(rr.load_reranker_config())
        bge_device = str(next(model.model.parameters()).device)
        rank_device = str(next(rank.parameters()).device)
        require(bge_device==rank_device=="cuda:0" and device.startswith("cuda"),"模型未共用同一张卡")
        return dict(gpu=torch.cuda.get_device_name(0),bge=bge_device,reranker=rank_device,
                    board_start_mib=gpu_used(),shared_lock=True,priority_burst=gpu_turns.burst,
                    total_mib=round(torch.cuda.get_device_properties(0).total_memory/2**20),
                    bge_loads=bge._load_bge_model_cached.cache_info().misses)


def passed(row):
    pairs=row.get("pairs",10)
    return (pairs>0 and row["both"]==row["gold"]==pairs and row["bank_deleted"] and not row["rejected"]
            and not row["timeouts"] and set(row["callback_status"])=={"embed_200","rerank_200"}
            and all(v>=pairs for v in row["callback_status"].values()))


async def check(pool, calls, *, capacity_test=False):
    directory = LAB.parent / ("phase26_gpu_"+datetime.now().strftime("%Y%m%d_%H%M%S_%f"))
    path = directory / "acceptance.json"
    live = os.environ.get("ZG_MEMORY_ENABLED")=="1"
    repeats=int(os.environ.get("ZG_GPU_CAPACITY_ROUNDS","1")) if capacity_test else 1
    require(1 <= repeats <= 3,"容量复测轮数须为 1 到 3")
    levels=(10,20,32)*repeats if capacity_test else (10,10,10)
    result = dict(profile=PROFILE,backend="milvus" if live else "backup",state="starting",
                  mode="capacity" if capacity_test else "acceptance",levels=levels,rounds=[])
    started = perf_counter()
    log("[gpu-check] 启动",directory.name,result["backend"])
    save(path,result)
    try:
        async with httpx.AsyncClient(trust_env=False,timeout=2) as client:
            async with asyncio.timeout(240):
                for port in (8888,8001):
                    while True:
                        try:
                            if (await client.get(f"http://127.0.0.1:{port}/health")).status_code==200:
                                break
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(1)
        result["device"] = await asyncio.to_thread(devices)
        log("[gpu-check] 连续回调上限",result["device"]["priority_burst"])
        result["state"]="running"
        save(path,result)
        cat = await asyncio.to_thread(Catalog) if live else None
        search = node_search_embedding if live else await asyncio.to_thread(backup_runner)
        for n,pairs in enumerate(levels,1):
            log("[gpu-check] 联合负载",n,"/",len(levels),"配对数",pairs)
            row = await combined(pool,calls,profile=PROFILE,search_fn=search,pairs=pairs)
            row["passed"]=passed(row)
            result["rounds"].append(row)
            save(path,result)
            log("[gpu-check] 记忆/商品/标准切片",row["recall"],row["product"],row["gold"],
                "Recall响应",row["recall_http"],"回调",row["callback_status"],
                "TEI拒绝",row["rejected"],"TEI超时",row["timeouts"])
            if capacity_test and not row["passed"] and pairs==10:
                raise RuntimeError("基础负载不通过，停止增加并发")
        result["mixed_pass"]=all(row["passed"] for row in result["rounds"])
        if live and not capacity_test and result["mixed_pass"]:
            from .gpu_quality import evaluate
            await evaluate(cat,directory)
        if live and capacity_test and os.getenv("ZG_VALIDATE_FRESH")=="1":
            from .validate_fresh import evaluate_fresh
            await evaluate_fresh(cat,directory)
        if live:
            await asyncio.to_thread(cat.check)
        result["device_after"]=await asyncio.to_thread(devices)
        require(result["device_after"]["bge_loads"]==result["device"]["bge_loads"]==1,
                "测试中模型重新加载")
        result["state"]="finished"
    except Exception as exc:
        result.update(state="failed",error=type(exc).__name__,
                      locations=[(Path(t.filename).name,t.lineno) for t in traceback.extract_tb(exc.__traceback__)[-6:]])
        log("[gpu-check] 失败",result["error"],result["locations"])
    finally:
        result["elapsed"]=round(perf_counter()-started,2)
        save(path,result)
        log("[gpu-check] 结束",result["state"],result["elapsed"],"秒，恢复普通服务",path)


async def serve(server, *, capacity_test=False):
    """在启动时观察真实回调，结束后移除观察器。无测试路由，不替换线上模型或查询配置。"""
    from kb.web.file_import_service import app
    calls = Counter()
    routes = {"/internal/embedding/embed":"embed","/internal/reranker/rerank":"rerank"}
    observing=True
    async def observed(scope,receive,send):
        kind = routes.get(scope.get("path")) if observing else None
        async def count(message):
            if message["type"]=="http.response.start":
                calls[f"{kind}_{message['status']}"] += 1
            await send(message)
        await normal(scope,receive,count if kind else send)
    running = asyncio.create_task(server.serve())
    while not server.started:
        if running.done():
            return await running
        await asyncio.sleep(.1)
    normal=server.config.loaded_app
    server.config.loaded_app=observed
    try:
        await check(app.state.tei,calls,capacity_test=capacity_test)
    except Exception as exc:
        log("[gpu-check] 无法保存验收记录，继续服务",type(exc).__name__)
    finally:
        observing=False
        server.config.loaded_app = normal
    await running
