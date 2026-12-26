"""项目日志：独立日志文件、运行编号、节点耗时，不输出业务正文或凭据。"""

import asyncio
from contextvars import ContextVar
from datetime import datetime
from functools import wraps
import logging
from pathlib import Path
import time
import traceback
import uuid


_run_id = ContextVar("workflow_log_run_id", default="-")
logger = logging.getLogger("zhanggui")
logger.addHandler(logging.NullHandler())


class RunContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        """把运行编号写入日志，不读取或输出工作流状态。"""
        record.run_id = _run_id.get()
        return True


def configure_logging(output_dir: str | Path = "outputs", level: str = "INFO",
                      log_file: str | Path | None = None) -> Path:
    """只配置本项目 logger；同时写终端和 UTF-8 文件，可重复初始化。"""
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ValueError("不支持的日志级别")
    path = (Path(log_file) if log_file else Path(output_dir) / "logs" /
            f"workflow_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.log")
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    file_handler = logging.FileHandler(path, encoding="utf-8")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(level)
    logger.propagate = False
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | run=%(run_id)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    for handler in (logging.StreamHandler(), file_handler):
        handler.setFormatter(formatter)
        handler.addFilter(RunContextFilter())
        logger.addHandler(handler)
    logger.info("日志已启用 | level=%s | file=%s", level, path)
    return path


def log_step(function):
    """记录同步节点/阶段的生命周期，保留签名、返回值与原异常。"""
    @wraps(function)
    def wrapped(*args, **kwargs):
        token = _run_id.set(uuid.uuid4().hex[:12]) if _run_id.get() == "-" else None
        started = time.perf_counter()
        name = function.__name__
        logger.info("[%s] 开始", name)
        try:
            result = function(*args, **kwargs)
        except Exception as exc:
            # 不打印异常消息和 traceback 原文，它们可能包含请求 URL、响应正文或密钥。
            frames = traceback.extract_tb(exc.__traceback__)
            locations = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in frames)
            logger.error("[%s] 失败 | 耗时=%.2fs | 异常类型=%s | 位置=%s",
                         name, time.perf_counter() - started, type(exc).__name__, locations)
            raise
        else:
            logger.info("[%s] 完成 | 耗时=%.2fs", name, time.perf_counter() - started)
            return result
        finally:
            if token is not None:
                _run_id.reset(token)
    return wrapped


def log_async_step(function):
    """异步节点在真正 await 执行时记录生命周期，而非创建协程时。"""
    @wraps(function)
    async def wrapped(*args, **kwargs):
        token = _run_id.set(uuid.uuid4().hex[:12]) if _run_id.get() == "-" else None
        started = time.perf_counter()
        name = function.__name__
        logger.info("[%s] 开始", name)
        try:
            result = await function(*args, **kwargs)
        except asyncio.CancelledError:
            logger.info("[%s] 取消 | 耗时=%.2fs", name, time.perf_counter() - started)
            raise
        except Exception as exc:
            frames = traceback.extract_tb(exc.__traceback__)
            locations = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in frames)
            logger.error("[%s] 失败 | 耗时=%.2fs | 异常类型=%s | 位置=%s",
                         name, time.perf_counter() - started, type(exc).__name__, locations)
            raise
        else:
            logger.info("[%s] 完成 | 耗时=%.2fs", name, time.perf_counter() - started)
            return result
        finally:
            if token is not None:
                _run_id.reset(token)
    return wrapped
