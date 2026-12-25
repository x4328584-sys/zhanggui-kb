"""Hindsight TEI 子集。单进程、独立有界推理队列，所有模型在掌柜加载。"""
import asyncio
import base64
import hmac
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from workflow_logging import logger
from app.lm.gpu_gate import gpu_turns


Text = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=32000, strip_whitespace=True)]


def _limit(key, default, upper):
    value = int(os.getenv(key) or str(default))
    if not 1 <= value <= upper:
        raise ValueError(f"{key} 必须在 1 至 {upper} 之间")
    return value


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inputs: list[Text] = Field(min_length=1, max_length=128)


class RankRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Text
    texts: list[Text] = Field(min_length=1, max_length=128)
    return_text: bool = False


def embed(texts):
    from kb.import_process.item_services import load_item_config
    from kb.import_process.bge_embeddings import load_bge_model
    from app.lm.gpu_gate import inference_lock
    import numpy as np

    config = load_item_config()
    rows = []
    # 掌柜的 Milvus 编码保持原有 Dense + Sparse。这里复用同一实例，省去词权重。
    # 纯 Dense 独立预算。保留原单条最大长度，限制每批填充后的 token 数。
    size = min(_limit("ZG_TEI_BATCH_SIZE", 16, 16), max(1, 8192 // config.bge_max_length))
    for i in range(0, len(texts), size):
        batch = texts[i:i+size]
        with inference_lock:
            model = load_bge_model(config.bge_model_path, config.bge_device, config.bge_fp16)
            output = model.encode(batch, batch_size=len(batch), max_length=config.bge_max_length,
                                  return_dense=True, return_sparse=False, return_colbert_vecs=False)
        dense = np.asarray(output["dense_vecs"], dtype=np.float32)
        if dense.shape != (len(batch), 1024) or not np.isfinite(dense).all():
            raise ValueError("向量输出无效")
        rows.extend(dense.tolist())
    return rows


def rerank(query, texts):
    from app.lm.reranker_utils import load_reranker_config, score_pairs
    scores = score_pairs(query, texts, load_reranker_config())
    return [{"index": i, "score": scores[i]} for i in sorted(range(len(texts)), key=scores.__getitem__, reverse=True)]


class Inference:
    def __init__(self, capacity=32, timeout=40):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tei-inference")
        self.capacity = asyncio.BoundedSemaphore(capacity)
        self.timeout = timeout
        self.inflight = self.peak = self.rejected = self.timeouts = 0
        self.merged = 0
        self.merge_limit = (_limit("ZG_TEI_BATCH_SIZE", 16, 16)
                            if gpu_turns.burst and os.getenv("ZG_TEI_MERGE_QUERIES", "1") == "1" else 1)
        self._pending = None
        self._pending_lock = Lock()

    def _submit(self, fn, args, start):
        # 只合并相邻且尚未开始的短查询。每条文本独立编码，按原下标分发。
        # 不等待凑批，长文本、原生批请求和重排均单独执行。
        merge = (self.merge_limit > 1 and fn is embed and len(args) == 1
                 and len(args[0]) == 1 and len(args[0][0]) <= 256)
        with self._pending_lock:
            previous = self._pending
            if merge and previous and len(previous[0]) < self.merge_limit:
                texts, future = previous
                texts.append(args[0][0])
                self.merged += 1
                return future, len(texts)-1
            self._pending = None
        texts = list(args[0]) if merge else None
        ticket = gpu_turns.reserve()
        def compute():
            with gpu_turns.turn(ticket):
                if merge:
                    with self._pending_lock:
                        if self._pending and self._pending[0] is texts:
                            self._pending = None
                wait = time.monotonic() - start
                logger.info("[tei] 开始推理 | 任务=%s | 等待=%.3fs", fn.__name__, wait)
                if not merge:
                    return fn(*args)
                rows = fn(texts)
                if len(rows) != len(texts):
                    raise ValueError("回调向量数不匹配")
                return rows
        try:
            with self._pending_lock:
                future = asyncio.get_running_loop().run_in_executor(self.pool, copy_context().run, compute)
                if merge:
                    self._pending = texts, future
        except Exception:
            gpu_turns.cancel(ticket)
            raise
        def cleanup(done):
            if done.cancelled() and merge:
                with self._pending_lock:
                    if self._pending and self._pending[1] is done:
                        self._pending = None
            gpu_turns.cancel(ticket)
        future.add_done_callback(cleanup)
        return future, 0 if merge else None

    async def call(self, fn, *args):
        start = time.monotonic()
        if self.capacity.locked():
            self.rejected += 1
            logger.warning("[tei] 队列已满 | 在途=%d", self.inflight)
            raise HTTPException(503, "推理队列已满")
        await self.capacity.acquire()
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            future, index = self._submit(fn, args, start)
        except Exception:
            self.inflight -= 1
            self.capacity.release()
            raise

        def release(done):
            self.inflight -= 1
            self.capacity.release()
            if not done.cancelled():
                done.exception()  # 超时后底层线程可能仍会报告异常
        future.add_done_callback(release)
        try:
            result = await asyncio.wait_for(asyncio.shield(future), self.timeout)
            if index is not None:
                result = [result[index]]
            logger.info("[tei] 模型任务=%s | 输出=%d | 耗时=%.2fs", fn.__name__, len(result), time.monotonic()-start)
            return result
        except TimeoutError:
            self.timeouts += 1
            logger.warning("[tei] 等待超时 | 在途=%d", self.inflight)
            raise HTTPException(504, "推理超时") from None
        except Exception as exc:
            logger.error("[tei] 失败类型=%s", type(exc).__name__)
            raise HTTPException(503, "推理暂不可用") from None

    async def close(self):
        await asyncio.to_thread(self.pool.shutdown, wait=True, cancel_futures=True)


def install(app):
    secret = os.getenv("ZG_TEI_SECRET", "")
    if not secret:
        return
    if len(secret) < 32 or not secret.isascii():
        raise ValueError("ZG_TEI_SECRET 需要至少32个随机 ASCII 字符")
    expected = b"Basic " + base64.b64encode(("hindsight:" + secret).encode())
    capacity = _limit("ZG_TEI_CAPACITY", 32, 48)
    batch = _limit("ZG_TEI_BATCH_SIZE", 16, 16)
    logger.info("[tei] 单工作线程 | 最大在途=%d | Dense批上限=%d | 回调连续上限=%d",
                capacity, batch, gpu_turns.burst)
    pool = app.state.tei = Inference(capacity=capacity)

    async def verify(request: Request):
        if (not request.client or request.client.host != "127.0.0.1" or request.url.hostname != "127.0.0.1"
                or "origin" in request.headers
                or not hmac.compare_digest(request.headers.get("authorization", "").encode(), expected)):
            raise HTTPException(403, "内部推理接口")
    router = APIRouter(prefix="/internal", dependencies=[Depends(verify)], include_in_schema=False)

    @router.get("/embedding/info")
    async def embedding_info():
        return {"model_id": "BAAI/bge-m3", "dimension": 1024}

    @router.get("/reranker/info")
    async def rerank_info():
        return {"model_id": "BAAI/bge-reranker-v2-m3"}

    @router.post("/embedding/embed")
    async def embeddings(payload: EmbeddingRequest):
        return await pool.call(embed, payload.inputs)

    @router.post("/reranker/rerank")
    async def reranking(payload: RankRequest):
        return await pool.call(rerank, payload.query, payload.texts)

    app.include_router(router)
