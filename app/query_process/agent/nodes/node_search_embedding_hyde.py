"""HyDE：生成假设文档，再以问题与假设的组合召回真实知识切片。"""

import asyncio
from copy import deepcopy
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import time
import traceback

import requests

from app.query_process.agent.nodes.node_search_embedding import (
    extract_search_context, load_search_settings, perform_embedding_search, search_stage,
)
from app.query_process.agent.prompts.hyde import HYDE_SYSTEM_PROMPT
from kb.import_process.item_services import ItemRecognitionConfig, post_service_json
from state import WorkflowState
from app.lm.answer_utils import AnswerConfig, generate_answer
from workflow_logging import logger, log_step, log_async_step

NODE_NAME = "node_search_embedding_hyde"


@dataclass(frozen=True)
class HyDEConfig:
    search_settings: ItemRecognitionConfig
    llm_settings: ItemRecognitionConfig
    max_tokens: int = 512
    max_chars: int = 1600

    def __post_init__(self):
        if type(self.max_tokens) is not int or not 64 <= self.max_tokens <= 1024:
            raise ValueError("HYDE_MAX_TOKENS 必须为 64 至 1024 的整数")
        if type(self.max_chars) is not int or not 128 <= self.max_chars <= 4000:
            raise ValueError("HYDE_MAX_CHARS 必须为 128 至 4000 的整数")


@log_step
def load_hyde_config() -> HyDEConfig:
    """共享模型/数据库配置，单独限制假设生成时长、重试和输出长度。"""
    search = load_search_settings()
    timeout = float(os.getenv("HYDE_TIMEOUT") or "20")
    attempts = int(os.getenv("HYDE_MAX_ATTEMPTS") or "2")
    if not 1 <= timeout <= 30 or not 1 <= attempts <= 2:
        raise ValueError("HYDE_TIMEOUT 必须为1至30秒，HYDE_MAX_ATTEMPTS必须为1至2次")
    llm = replace(search, llm_model=(os.getenv("HYDE_LLM_MODEL") or os.getenv("LLM_DEFAULT_MODEL")
                                    or search.llm_model).strip(),
                  llm_base=(os.getenv("OPENAI_API_BASE") or search.llm_base).strip(),
                  llm_key=(os.getenv("OPENAI_API_KEY") or search.llm_key).strip(),
                  timeout=timeout, attempts=attempts)
    return HyDEConfig(search, llm, max_tokens=int(os.getenv("HYDE_MAX_TOKENS") or "512"),
                      max_chars=int(os.getenv("HYDE_MAX_CHARS") or "1600"))


def _messages(query, names):
    return [{"role": "system", "content": HYDE_SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(
                {"question": query, "item_names": names}, ensure_ascii=False)}]


@log_async_step
async def create_hyde_async(query: str, names: list[str], config: HyDEConfig) -> str:
    """沿用非流式 Chat Completions 的正文校验、总超时、有限重试与取消。"""
    llm = config.llm_settings
    settings = AnswerConfig(model=llm.llm_model, base_url=llm.llm_base, api_key=llm.llm_key,
                            max_tokens=config.max_tokens, temperature=llm.temperature,
                            max_chars=config.max_chars, timeout=llm.timeout, max_attempts=llm.attempts)
    text = await generate_answer(_messages(query, names), is_stream=False, config=settings)
    logger.info("[node_search_embedding_hyde] 异步生成完成 | 字符数=%d", len(text))
    return text.strip()


@log_step
def step_1_create_hyde_doc(query: str, item_names: list[str], config: HyDEConfig) -> str:
    """只接受完整的可见正文；空、拒绝、工具调用及截断输出均不用于检索。"""
    # 独立调用也执行相同的输入校验，保持商品名称原样，避免悄悄扩大范围。
    query, names = extract_search_context({"rewritten_query": query, "item_names": item_names})
    settings = config.llm_settings
    if not settings.llm_base or not settings.llm_key or not settings.llm_model:
        raise ValueError("HyDE 文本模型配置不完整")
    payload = {
        "model": settings.llm_model, "temperature": settings.temperature,
        "max_tokens": config.max_tokens, "stream": False,
        "messages": _messages(query, names),
    }
    # 百炼 Qwen 使用非思考模式生成短文本；其它兼容模型不传此扩展字段。
    if settings.llm_model.lower().startswith("qwen"):
        payload["enable_thinking"] = False
    logger.info("[step_1_create_hyde_doc] 生成假设文档 | 问题字符=%d | 商品数=%d | 最大token=%d",
                len(query), len(names), config.max_tokens)
    with search_stage("生成HyDE假设文档", node_name=NODE_NAME), requests.Session() as session:
        response = post_service_json(session, settings.llm_base.rstrip("/") + "/chat/completions",
                                     settings.llm_key, payload, settings, "hyde_generate")
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("HyDE 模型响应结构无效")
    choice = choices[0]
    message = choice.get("message")
    if (choice.get("finish_reason") != "stop" or not isinstance(message, dict)
            or message.get("role") != "assistant" or message.get("tool_calls") or message.get("refusal")):
        raise ValueError("HyDE 模型没有返回完整正文")
    content = message.get("content")
    if not isinstance(content, str) or not content.strip() or len(content.strip()) > config.max_chars:
        raise ValueError("HyDE 假设文档为空或超出长度上限")
    document = content.strip()
    if "<think>" in document.lower() or "</think>" in document.lower():
        raise ValueError("HyDE 正文不应包含思考过程")
    logger.info("[step_1_create_hyde_doc] 假设文档已生成 | 字符数=%d | 用途=仅检索辅助", len(document))
    return document


@log_step
def step_2_search_embedding_hyde(query: str, document: str, item_names: list[str], config: HyDEConfig) -> dict:
    """问题加假设文档一次编码，商品和生效版本双重过滤，只返回真实库中证据。"""
    query, names = extract_search_context({"rewritten_query": query, "item_names": item_names})
    if not isinstance(document, str) or not document.strip() or len(document.strip()) > config.max_chars:
        raise ValueError("HyDE 假设文档为空或超出长度上限")
    text = query + "\n\n" + document.strip()
    logger.info("[step_2_search_embedding_hyde] 增强文本已构建 | 问题字符=%d | 假设字符=%d | 商品数=%d",
                len(query), len(document.strip()), len(names))
    # encode_bge_texts 会先校验组合文本 token 长度；超长明确失败，不截断用户问题。
    return perform_embedding_search(text, names, config.search_settings, direction="hyde_vector")


class _HydeCall:
    """同步调试和异步主图共用状态契约，所有分支只返回本次的局部更新。"""

    def __init__(self, state):
        self.started = time.monotonic()
        self.query, self.names = extract_search_context(state)
        self.updates = {"hypothetical_answer": "", "hyde_chunks": [], "hyde_embedding_chunks": [],
                        "hyde_dense_vector": [], "hyde_sparse_vector": {}, "query_node_trace": [NODE_NAME]}
        directions = state.get("retrieval_plan", {}).get("enabled_directions", ["hyde_vector"])
        self.skip = ("DIRECTION_DISABLED" if "hyde_vector" not in directions else
                     "STUB_NOT_IMPLEMENTED" if state.get("query_execution_mode") == "stub" else "")
        self.stage = "config"

    def empty(self, code, status="skipped"):
        logger.info("[%s] 分支=%s | 状态=%s | 结果数=0", NODE_NAME, code, status)
        return {**self.updates, "retrieval_results": {"hyde_vector": {
            "query": self.query, "chunks": [], "status": status, "error_code": code,
            "elapsed_seconds": time.monotonic() - self.started}}}

    def failed(self, error):
        positions = " -> ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}"
                                for f in traceback.extract_tb(error.__traceback__))
        logger.error("[%s] 补充召回失败 | 阶段=%s | 异常类型=%s | 位置=%s | 结果数=0",
                     NODE_NAME, self.stage, type(error).__name__, positions)
        code = {"config": "HYDE_CONFIG_FAILED", "generate": "HYDE_GENERATION_FAILED",
                "retrieve": "HYDE_RETRIEVAL_FAILED"}[self.stage]
        return self.empty(code, "failed")

    def ready(self, config):
        llm = config.llm_settings
        if not all((llm.llm_base, llm.llm_key, llm.llm_model)):
            logger.warning("[%s] 文本模型未配置 | 跳过HyDE | 结果数=0", NODE_NAME)
            return False
        self.stage = "generate"
        return True

    def retrieve(self, document, config):
        self.stage = "retrieve"
        result = step_2_search_embedding_hyde(self.query, document, self.names, config)
        chunks = result["chunks"]
        logger.info("[%s] 完成双路召回 | 结果数=%d | 输出=hyde_embedding_chunks,hyde_chunks,hyde_vector | 耗时=%.2fs",
                    NODE_NAME, len(chunks), time.monotonic() - self.started)
        return {**self.updates, "hypothetical_answer": document, "hyde_chunks": deepcopy(chunks),
                "hyde_embedding_chunks": deepcopy(chunks),
                "hyde_dense_vector": list(result["dense"]), "hyde_sparse_vector": dict(result["sparse"]),
                "retrieval_results": {"hyde_vector": {
                    "query": self.query, "chunks": deepcopy(chunks), "status": "complete",
                    "elapsed_seconds": time.monotonic() - self.started}}}


@log_step
def node_search_embedding_hyde(state: WorkflowState) -> dict:
    """仅保留给同步调用者和旧实验。"""
    call = _HydeCall(state)
    if call.skip:
        return call.empty(call.skip)
    try:
        config = load_hyde_config()
        if not call.ready(config):
            return call.empty("HYDE_NOT_CONFIGURED")
        return call.retrieve(step_1_create_hyde_doc(call.query, call.names, config), config)
    except Exception as error:
        return call.failed(error)


@log_async_step
async def node_search_embedding_hyde_async(state: WorkflowState, *, offload=asyncio.to_thread) -> dict:
    """HTTP 等待在事件循环内，仅配置读取和实际双向量检索交给工作线程。"""
    call = _HydeCall(state)
    if call.skip:
        return call.empty(call.skip)
    try:
        config = await offload(load_hyde_config)
        if not call.ready(config):
            return call.empty("HYDE_NOT_CONFIGURED")
        document = await create_hyde_async(call.query, call.names, config)
        return await offload(call.retrieve, document, config)
    except Exception as error:
        return call.failed(error)


__all__ = ["node_search_embedding_hyde", "node_search_embedding_hyde_async",
           "step_1_create_hyde_doc", "step_2_search_embedding_hyde"]
