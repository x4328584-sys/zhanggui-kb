"""RAGAS 裁判、BGE-M3 稠密向量适配和单轮数据集。"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import replace
from hashlib import sha256
from importlib.metadata import version
import logging
import math
import os
from pathlib import Path
from threading import Event, Thread
import time
from urllib.parse import urlsplit

from dotenv import load_dotenv
from langchain_core.embeddings import Embeddings

from kb.import_process.bge_embeddings import encode_bge_texts
from kb.import_process.item_services import load_item_config
from workflow_logging import logger, log_step


ROOT = Path(__file__).resolve().parents[2]
_MAX_EMBED_CHARS = 1800


def _privacy_settings():
    # 必须先于 RAGAS 首次导入。整个评估进程（含查询阶段）都禁用远端追踪。
    os.environ.update(RAGAS_DO_NOT_TRACK="true", HF_HUB_DISABLE_TELEMETRY="1",
                      LANGCHAIN_TRACING="false", LANGCHAIN_TRACING_V2="false",
                      LANGSMITH_TRACING="false")


@contextmanager
def _quiet_judge_sdks():
    # RAGAS 的指标任务异常及 OpenAI 的 DEBUG 日志可能含提示词、回复和请求头。
    namespaces = ("ragas", "langchain", "langchain_core", "langchain_openai", "langsmith",
                  "openai", "httpcore", "httpx", "httpx2", "httpcore2")
    originals = []
    class JobFailureHandler(logging.Handler):
        def emit(self, record):
            if (record.name == "ragas.executor" and record.levelno >= logging.ERROR
                    and isinstance(record.args, tuple) and len(record.args) == 3
                    and type(record.args[0]) is int and isinstance(record.args[1], str)
                    and record.args[1].isidentifier()):
                logger.warning("[RAGAS] 指标任务失败 | 序号=%d | 类型=%s | 位置=executor.py:%d",
                               record.args[0], record.args[1], record.lineno)

    # 已有的子 logger 也可能带自己的 handler（例如调用方显式启用了 HTTP 调试）。
    children = [name for name, obj in logging.Logger.manager.loggerDict.copy().items()
                if isinstance(obj, logging.Logger) and obj.handlers
                and any(name.startswith(prefix + ".") for prefix in namespaces)]
    for name in (*namespaces, *children):
        sdk = logging.getLogger(name)
        originals.append((sdk, sdk.handlers, sdk.propagate))
        sdk.handlers, sdk.propagate = [logging.NullHandler()], False
    executor = logging.getLogger("ragas.executor")
    failure_handler = JobFailureHandler()
    executor.addHandler(failure_handler)
    try:
        yield
    finally:
        executor.removeHandler(failure_handler)
        for sdk, handlers, propagate in originals:
            sdk.handlers, sdk.propagate = handlers, propagate


def _judge_settings():
    load_dotenv(ROOT / ".env", override=False)
    _privacy_settings()
    base = (os.getenv("EVAL_LLM_BASE_URL") or os.getenv("OPENAI_API_BASE") or "").strip()
    key = (os.getenv("EVAL_LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
    model = (os.getenv("EVAL_LLM_MODEL") or os.getenv("LLM_DEFAULT_MODEL") or "qwen-plus").strip()
    parsed = urlsplit(base)
    if (not key or not model or parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("请配置有效的评估裁判模型、服务地址与密钥")
    return base, key, model


def judge_config_signature() -> dict:
    """生成可公开写入对比元数据的裁判配置，不读取模型权重，不导出密钥或地址。"""
    base, _, model = _judge_settings()
    settings = load_item_config()
    return {
        "model": model,
        "provider_endpoint_sha256": sha256(base.rstrip("/").encode()).hexdigest(),
        "embedding": "BGE-M3/dense",
        "embedding_model_dir": Path(settings.bge_model_path).name,
        "embedding_device": settings.bge_device,
        "embedding_fp16": settings.bge_fp16,
        "embedding_max_tokens": max(2048, settings.bge_max_length),
        "embedding_max_chars": _MAX_EMBED_CHARS,
        "ragas": version("ragas"),
        "langchain_openai": version("langchain-openai"),
    }


class ProjectBGEEmbeddings(Embeddings):
    """仅向裁判返回本地 BGE-M3 的 dense 向量，保持一项输入对应一行。"""

    def __init__(self):
        base = load_item_config()
        self._settings = replace(base, bge_max_length=max(base.bge_max_length, 2048))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        safe_texts = [text.strip()[:_MAX_EMBED_CHARS] or "[EMPTY]" for text in texts]
        truncated = sum(len(text.strip()) > _MAX_EMBED_CHARS for text in texts)
        empty = sum(not text.strip() for text in texts)
        if truncated or empty:
            logger.warning("[ProjectBGEEmbeddings] 输入调整 | 截短=%d | 空文本占位=%d", truncated, empty)
        return encode_bge_texts(safe_texts, self._settings)["dense"]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


@log_step
def step_1_init_eval_components():
    """初始化裁判和五个独立指标实例，不发送请求，不预加载 BGE 权重。"""
    base, key, model = _judge_settings()
    with _quiet_judge_sdks():
        from langchain_openai import ChatOpenAI
        from ragas.embeddings import LangchainEmbeddingsWrapper
        from ragas.llms import LangchainLLMWrapper
        from ragas.metrics import AnswerCorrectness, AnswerRelevancy, ContextPrecision, ContextRecall, Faithfulness

        client = ChatOpenAI(model=model, api_key=key, base_url=base, temperature=0.0,
                            timeout=120, max_retries=0, verbose=False, use_responses_api=False)
        llm = LangchainLLMWrapper(client)
        embeddings = LangchainEmbeddingsWrapper(ProjectBGEEmbeddings())
        metrics = [Faithfulness(), AnswerRelevancy(), ContextPrecision(), ContextRecall(), AnswerCorrectness()]
    logger.info("[step_1_init_eval_components] 裁判就绪 | 指标数=%d | 向量=BGE-M3 dense", len(metrics))
    return llm, embeddings, metrics


@log_step
def step_4_build_dataset(samples, pipeline_results):
    """保持题目顺序并校验逐题字段；澄清、失败时允许空答案与零条上下文。"""
    _privacy_settings()
    from datasets import Dataset

    answers = pipeline_results["answer"]
    contexts = pipeline_results["contexts"]
    if not samples or not (len(samples) == len(answers) == len(contexts)):
        raise ValueError("样本为空或评估字段行数不一致")
    data = {"question": [], "answer": [], "contexts": [], "ground_truth": []}
    for sample, answer, row_contexts in zip(samples, answers, contexts, strict=True):
        question, reference = sample["question"], sample["ground_truth"]
        if (not isinstance(question, str) or not question.strip()
                or not isinstance(reference, str) or not reference.strip()
                or not isinstance(answer, str) or not isinstance(row_contexts, list)
                or not all(isinstance(item, str) for item in row_contexts)):
            raise ValueError("评估样本字段类型错误或问题、参考答案为空")
        data["question"].append(question)
        data["ground_truth"].append(reference)
        data["answer"].append(answer)
        data["contexts"].append(row_contexts)
    dataset = Dataset.from_dict(data)
    logger.info("[step_4_build_dataset] 数据集就绪 | 样本数=%d | 无上下文=%d",
                len(dataset), sum(not row for row in contexts))
    return dataset


class _JudgeProgress:
    """接收 RAGAS 0.2.15 的进度更新。心跳仅记录完成的指标任务数。"""

    def __init__(self, total):
        self.total, self.done = total, 0

    def update(self, count):
        self.done += count

    def report(self, stopped, started):
        while not stopped.wait(15):
            logger.info("[step_5_run_ragas_evaluation] 等待打分 | 已返回=%d/%d | 耗时=%.1fs",
                        self.done, self.total, time.monotonic() - started)


@log_step
def step_5_run_ragas_evaluation(dataset, metrics, llm, embeddings, max_workers: int = 2):
    """在有界并发下执行 RAGAS，保留失败指标的 NaN 和原始题序。"""
    if type(max_workers) is not int or max_workers <= 0:
        raise ValueError("max_workers 必须为正整数")
    if not metrics or llm is None or embeddings is None:
        raise ValueError("请传入项目评估组件，禁止使用 RAGAS 隐式默认裁判")
    _privacy_settings()
    from langsmith import tracing_context
    from ragas import RunConfig, evaluate
    # 上游把禁追踪开关缓存到进程；即便调用方之前导入过 RAGAS 也要生效。
    from ragas._analytics import do_not_track
    do_not_track.cache_clear()

    total = len(dataset) * len(metrics)
    logger.info("[step_5_run_ragas_evaluation] 开始打分 | 样本数=%d | 任务数=%d | 并发=%d",
                len(dataset), total, max_workers)
    progress, stopped = _JudgeProgress(total), Event()
    waiter = Thread(target=copy_context().run, args=(progress.report, stopped, time.monotonic()), daemon=True)
    waiter.start()
    try:
        with _quiet_judge_sdks(), tracing_context(enabled=False):
            results = evaluate(dataset=dataset, metrics=metrics, llm=llm, embeddings=embeddings,
                               run_config=RunConfig(max_workers=max_workers, timeout=120, max_retries=3),
                               raise_exceptions=False, show_progress=False, _pbar=progress)
    finally:
        stopped.set()
        waiter.join()
    invalid = sum(not math.isfinite(value) for row in results.scores for value in row.values())
    if invalid:
        logger.warning("[step_5_run_ragas_evaluation] 指标缺失 | 无有效得分数=%d/%d", invalid, total)
    logger.info("[step_5_run_ragas_evaluation] 结果已返回 | 样本数=%d | 指标任务=%d/%d",
                len(results.scores), progress.done, total)
    return results
