"""BGE 重排序模型：本地单例加载、串行分批推理及安全进度日志。"""

from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
from threading import Event, RLock, Thread
from app.lm.gpu_gate import gpu_turns, inference_lock as _inference_lock
import time
from typing import Any

from dotenv import load_dotenv

from workflow_logging import logger, log_step

ROOT = Path(__file__).resolve().parents[2]
_model_lock = RLock()
_cached_model: tuple[tuple[str, str, bool], tuple[Any, Any, str]] | None = None


@dataclass(frozen=True)
class RerankerConfig:
    """模型参数；CPU 始终使用 FP32，最大长度包含问题、正文和特殊 token。"""

    model_path: str
    device: str = "auto"
    use_fp16: bool = True
    batch_size: int = 4
    max_length: int = 1024

    def __post_init__(self):
        if not isinstance(self.model_path, str) or not self.model_path.strip():
            raise ValueError("RERANKER_MODEL_PATH 必须是非空本地目录")
        if (not isinstance(self.device, str)
                or re.fullmatch(r"auto|cpu|cuda(?::[0-9]+)?", self.device) is None):
            raise ValueError("RERANKER_DEVICE 只支持 auto、cpu、cuda 或 cuda:N")
        if type(self.use_fp16) is not bool:
            raise ValueError("RERANKER_USE_FP16 必须是布尔值")
        if type(self.batch_size) is not int or not 1 <= self.batch_size <= 64:
            raise ValueError("RERANKER_BATCH_SIZE 必须是 1 到 64 的整数")
        if type(self.max_length) is not int or not 32 <= self.max_length <= 8192:
            raise ValueError("RERANKER_MAX_LENGTH 必须是 32 到 8192 的整数")


@log_step
def load_reranker_config() -> RerankerConfig:
    """读取根目录 .env；进程环境优先，不打印任何环境变量原文。"""
    load_dotenv(ROOT / ".env", override=False)
    raw_fp16 = os.getenv("RERANKER_USE_FP16", "true").strip().lower()
    if raw_fp16 not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
        raise ValueError("RERANKER_USE_FP16 配置无效")
    try:
        batch_size = int(os.getenv("RERANKER_BATCH_SIZE", "4"))
        max_length = int(os.getenv("RERANKER_MAX_LENGTH", "1024"))
    except (ValueError, TypeError):
        raise ValueError("Reranker 的批大小或长度配置无效") from None
    config = RerankerConfig(
        model_path=os.getenv("RERANKER_MODEL_PATH", "models/bge-reranker-v2-m3").strip(),
        device=os.getenv("RERANKER_DEVICE", "auto").strip().lower(),
        use_fp16=raw_fp16 in {"true", "1", "yes", "on"},
        batch_size=batch_size,
        max_length=max_length,
    )
    logger.info("[load_reranker_config] 参数就绪 | 设备=%s | FP16=%s | 批大小=%d | 最大token=%d",
                config.device, config.use_fp16, config.batch_size, config.max_length)
    return config


@contextmanager
def reranker_stage(stage: str):
    """锁等待、模型加载和批次推理每 15 秒报告一次，结束时回收线程。"""
    stopped, started = Event(), time.monotonic()

    def report():
        while not stopped.wait(15):
            logger.info("[reranker] 阶段=%s | 处理中 | 耗时=%.1fs", stage, time.monotonic() - started)

    logger.info("[reranker] 阶段=%s | 开始", stage)
    worker = Thread(target=copy_context().run, args=(report,), daemon=True)
    worker.start()
    try:
        yield
    except BaseException:
        logger.debug("[reranker] 阶段=%s | 已停止 | 耗时=%.1fs", stage, time.monotonic() - started)
        raise
    else:
        logger.info("[reranker] 阶段=%s | 完成 | 耗时=%.1fs", stage, time.monotonic() - started)
    finally:
        stopped.set()
        worker.join()


@log_step
def resolve_reranker_device(config: RerankerConfig) -> tuple[str, bool]:
    """选择实际设备和精度；显式请求不可用 GPU 时失败，不静默换设备。"""
    import torch

    device = config.device
    if device == "auto":
        device = "cuda:0" if torch.cuda.is_available() else "cpu"
    elif device == "cuda":
        device = "cuda:0"
    if device.startswith("cuda"):
        if not torch.cuda.is_available():
            raise RuntimeError("Reranker 配置了 CUDA，但 GPU 不可用")
        if int(device.split(":", 1)[1]) >= torch.cuda.device_count():
            raise ValueError("Reranker 的 GPU 序号不存在")
    use_fp16 = config.use_fp16 and device != "cpu"
    logger.info("[resolve_reranker_device] 设备=%s | 精度=%s", device, "FP16" if use_fp16 else "FP32")
    return device, use_fp16


@log_step
def load_reranker_model(config: RerankerConfig) -> tuple[Any, Any, str]:
    """初始化锁覆盖缓存检查及构造，同模型/设备/精度只保留一个缓存实例。"""
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    global _cached_model
    path = Path(config.model_path).expanduser()
    path = (path if path.is_absolute() else ROOT / path).resolve(strict=True)
    if not path.is_dir():
        raise ValueError("Reranker 模型路径必须是本地目录")
    device, use_fp16 = resolve_reranker_device(config)
    cache_key = (str(path), device, use_fp16)
    with reranker_stage("等待模型初始化锁"):
        _model_lock.acquire()
    try:
        if _cached_model is not None and _cached_model[0] == cache_key:
            logger.debug("[load_reranker_model] 复用已加载模型")
            return _cached_model[1]
        for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors"):
            target = path / name
            if not target.is_file() or target.stat().st_size <= 0:
                raise ValueError("Reranker 本地模型文件不完整")
        # 配置发生变更时替换缓存，避免不同配置的模型永久累积占用显存。
        _cached_model = None
        with reranker_stage("加载本地重排序模型"):
            tokenizer = AutoTokenizer.from_pretrained(
                str(path), local_files_only=True, trust_remote_code=False,
            )
            model = AutoModelForSequenceClassification.from_pretrained(
                str(path), local_files_only=True, trust_remote_code=False,
                use_safetensors=True,
                torch_dtype=torch.float16 if use_fp16 else torch.float32,
            ).to(device).eval()
        runtime = (tokenizer, model, device)
        _cached_model = (cache_key, runtime)
        logger.info("[load_reranker_model] 本地模型已就绪 | 设备=%s | FP16=%s", device, use_fp16)
        return runtime
    finally:
        _model_lock.release()


@log_step
@gpu_turns.turn()
def score_pairs(query: str, texts: list[str], config: RerankerConfig) -> list[float]:
    """按原顺序返回 sigmoid 相关性分数；分数不代表概率，失败不返回部分结果。"""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Reranker 的问题必须是非空字符串")
    if not isinstance(texts, list) or any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ValueError("Reranker 的文档必须是非空字符串列表")
    if not isinstance(config, RerankerConfig):
        raise ValueError("Reranker 的配置类型无效")
    if not texts:
        logger.info("[score_pairs] 文档为空 | 跳过模型加载")
        return []
    import torch

    inputs = list(texts)
    scores: list[float] = []
    truncated_total = 0
    logger.info("[score_pairs] 输入文档=%d | 批大小=%d | 最大token=%d",
                len(inputs), config.batch_size, config.max_length)
    with reranker_stage("等待重排序推理锁"):
        _inference_lock.acquire()
    try:
        tokenizer, model, device = load_reranker_model(config)
        for start in range(0, len(inputs), config.batch_size):
            batch = inputs[start:start + config.batch_size]
            pairs = [[query, text] for text in batch]
            with reranker_stage("分批文本编码和重排序推理"):
                # 先测量完整 pair 长度，只记录截断数量，不记录问题、正文或分数。
                full_tokens = tokenizer(pairs, padding=False, truncation=False, return_length=True,
                                        return_attention_mask=False, return_token_type_ids=False,
                                        verbose=False)
                truncated = sum(length > config.max_length for length in full_tokens["length"])
                truncated_total += truncated
                del full_tokens
                encoded = tokenizer(pairs, padding=True, truncation=True, max_length=config.max_length,
                                    return_tensors="pt").to(device)
                with torch.inference_mode():
                    logits = model(**encoded).logits
                    if (tuple(logits.shape) not in {(len(batch),), (len(batch), 1)}
                            or not torch.isfinite(logits).all().item()):
                        raise ValueError("Reranker 输出形状或数值无效")
                    values = torch.sigmoid(logits.reshape(-1).float()).cpu().tolist()
                if len(values) != len(batch) or any(not math.isfinite(value) or not 0 <= value <= 1 for value in values):
                    raise ValueError("Reranker 返回分数无效")
                scores.extend(float(value) for value in values)
                # 及时释放本批 GPU tensor 引用，避免下一批分配时仍保留上一批输入。
                del encoded, logits
            if truncated:
                logger.warning("[score_pairs] 本批超长文本已截断用于打分 | 数量=%d | 最大token=%d",
                               truncated, config.max_length)
            logger.info("[score_pairs] 批次完成 | 已完成=%d/%d | 本批=%d | 截断=%d",
                        len(scores), len(inputs), len(batch), truncated)
        if len(scores) != len(inputs):
            raise ValueError("Reranker 返回分数数量不一致")
        logger.info("[score_pairs] 评分完成 | 文档数=%d | 截断总数=%d", len(scores), truncated_total)
        return scores
    finally:
        _inference_lock.release()


__all__ = ["RerankerConfig", "load_reranker_config", "score_pairs"]
