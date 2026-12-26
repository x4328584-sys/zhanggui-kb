"""工作进程按租约领取任务，不持有数据库连接或模型锁等待 Hindsight。"""
import asyncio
from contextlib import nullcontext

from app.query_process.tuning import use_query_profile
from workflow_logging import logger
from .facts import extract
from .queue import error_location, operation_label


PROGRESS_INTERVAL = 20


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

    async def run_job(self, job):
        """执行一次领取。回执状态不明时返回 False，沿用主循环的恢复等待。"""
        loop = asyncio.get_running_loop()
        started = loop.time()
        op = operation_label(job)
        stage = "处理"
        logger.info("[memory.worker] 开始 | 操作=%s | 尝试=%d", op, job["attempts"])

        def progress():
            nonlocal timer
            logger.info("[memory.worker] %s中 | 操作=%s | 耗时=%.2fs", stage, op, loop.time() - started)
            timer = loop.call_later(PROGRESS_INTERVAL, progress)

        timer = loop.call_later(PROGRESS_INTERVAL, progress)
        failure = None
        try:
            try:
                async with asyncio.timeout(140):
                    await self.process(job)
            except Exception as exc:
                failure = exc
            stage = "写入回执"
            matched = await asyncio.to_thread(self.store.finish, job, failure, elapsed=loop.time() - started)
        except asyncio.CancelledError:
            # 取消等待不会中断已启动的数据库线程，不能据此推断回执是否落库。
            logger.info("[memory.worker] 取消等待 | 阶段=%s | 操作=%s | 耗时=%.2fs",
                        stage, op, loop.time() - started)
            raise
        except Exception as exc:
            logger.warning("[memory.worker] 回执状态待核 | 操作=%s | 耗时=%.2fs | 异常=%s | 位置=%s",
                           op, loop.time() - started, type(exc).__name__, error_location(exc))
            return False
        finally:
            timer.cancel()

        elapsed = loop.time() - started
        if not matched:
            logger.warning("[memory.worker] 忽略过期回执 | 操作=%s | 耗时=%.2fs", op, elapsed)
        elif failure is None:
            logger.info("[memory.worker] 完成 | 操作=%s | 耗时=%.2fs", op, elapsed)
        return True

    async def run(self):
        while True:
            try:
                self.wake.clear()
                await asyncio.to_thread(self.store.maintain)
                job = await asyncio.to_thread(self.store.claim)
                if job and await self.run_job(job):
                    continue
            except Exception as exc:
                logger.warning("[memory.worker] 等待恢复 | 类型=%s | 位置=%s",
                               type(exc).__name__, error_location(exc))
            try:
                await asyncio.wait_for(self.wake.wait(), 4)
            except TimeoutError:
                pass
