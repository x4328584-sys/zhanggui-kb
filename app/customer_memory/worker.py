"""工作进程按租约领取任务，不持有数据库连接或模型锁等待 Hindsight。"""
import asyncio
from contextlib import nullcontext
import time

from app.query_process.tuning import use_query_profile
from workflow_logging import logger
from .facts import extract


class Worker:
    def __init__(self, store, engine):
        self.store = store
        self.engine = engine
        self.wake = asyncio.Event()

    async def process(self, job):
        scope, op, doc = job["scope"], job["operation"], job["target"]
        if op == "extract":
            user = await asyncio.to_thread(self.store.source, job)
            if user:
                # 任务可能在重启后才被领取。只读已按 scope 和发件箱核验的来源会话，
                # 既不继承前一个任务的策略，也不依赖领取时的试用开关。
                trial = user.get("session_id", "").startswith("p32_")
                with use_query_profile("p32-combined") if trial else nullcontext():
                    if trial:
                        logger.info("[memory.worker] 试用提取 | 配置=p32-combined")
                    facts = await extract(user["text"])
                    await asyncio.to_thread(self.store.commit, job, facts)
        elif op == "retain":
            rows = await asyncio.to_thread(self.store.active, scope, [doc])
            if rows:
                try:
                    await self.engine.retain(rows[0])
                finally:
                    if not await asyncio.to_thread(self.store.active, scope, [doc]):
                        await asyncio.to_thread(self.store.compensate, scope, doc)
            elif job.get("attempts", 1) > 1:
                await asyncio.to_thread(self.store.compensate, scope, doc)
        elif op == "delete":
            if not await asyncio.to_thread(self.store.active, scope, [doc]):
                await self.engine.delete(scope, doc)
        else:
            raise ValueError("未知记忆操作")

    async def run(self):
        while True:
            try:
                self.wake.clear()
                await asyncio.to_thread(self.store.maintain)
                job = await asyncio.to_thread(self.store.claim)
                if job:
                    start = time.monotonic()
                    logger.info("[memory.worker] 开始 | 操作=%s", job["operation"])
                    try:
                        async with asyncio.timeout(140):
                            await self.process(job)
                    except Exception as exc:
                        await asyncio.to_thread(self.store.finish, job, exc)
                    else:
                        await asyncio.to_thread(self.store.finish, job)
                        logger.info("[memory.worker] 完成 | 操作=%s | 耗时=%.2fs", job["operation"], time.monotonic()-start)
                    continue
            except Exception as exc:
                logger.warning("[memory.worker] 等待恢复 | 类型=%s", type(exc).__name__)
            try:
                await asyncio.wait_for(self.wake.wait(), 4)
            except TimeoutError:
                pass
