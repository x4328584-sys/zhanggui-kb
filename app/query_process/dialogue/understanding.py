"""无副作用的异步意图理解：严格结构、有限格式重试和有界上下文。"""

import asyncio
import json
import math
import os
from pathlib import Path

from dotenv import load_dotenv

from app.lm.answer_utils import AnswerConfig, generate_answer
from app.query_process.agent.prompts.intent import build_intent_messages
from app.query_process.dialogue.consistency import enforce_topic_consistency
from kb.import_process.node_item_name_recognition import normalize_item_name
from workflow_logging import logger, log_async_step, log_step

ROOT = Path(__file__).resolve().parents[3]
INTENTS = frozenset({"product_query", "knowledge_query", "greet", "goodbye", "help", "cancel", "resume", "fallback"})
OPERATIONS = frozenset({"start", "continue", "interrupt", "resume", "cancel", "reply"})
UNDERSTANDING_KEYS = frozenset({"intent", "confidence", "rewritten_query", "item_names", "operation", "needs_clarification"})


@log_step
def load_intent_config() -> AnswerConfig:
    """意图专用配置回退共享文本模型；格式重试由 understand_turn 统一限制。"""
    load_dotenv(ROOT / ".env", override=False)
    env = lambda name: (os.getenv(name) or "").strip()
    try:
        return AnswerConfig(
            model=env("INTENT_LLM_MODEL") or env("LLM_DEFAULT_MODEL") or "qwen-flash",
            base_url=env("INTENT_LLM_BASE_URL") or env("OPENAI_API_BASE"),
            api_key=env("INTENT_LLM_API_KEY") or env("OPENAI_API_KEY"),
            temperature=float(env("INTENT_LLM_TEMPERATURE") or "0"),
            timeout=float(env("INTENT_LLM_TIMEOUT") or "30"),
            max_tokens=int(env("INTENT_LLM_MAX_TOKENS") or "1600"),
            max_chars=8000, max_attempts=2,
        )
    except (TypeError, ValueError):
        raise ValueError("意图模型配置缺失或无效，请检查 INTENT_LLM_* 与共享模型配置") from None


@log_step
def validate_understanding(value, *, original_query=None, dialogue_state=None, has_history=False) -> dict:
    """校验严格六字段；给出原句时同时执行本地主题一致性防护。"""
    if not isinstance(value, dict) or set(value) != UNDERSTANDING_KEYS:
        raise ValueError("意图结果必须只包含约定的六个字段")
    if (not isinstance(value["intent"], str) or value["intent"] not in INTENTS
            or not isinstance(value["operation"], str) or value["operation"] not in OPERATIONS):
        raise ValueError("意图或操作枚举无效")
    confidence = value["confidence"]
    if type(confidence) not in {int, float} or not math.isfinite(confidence) or not 0 <= confidence <= 1:
        raise ValueError("意图置信值必须为 0 至 1 的有限数值")
    if type(value["needs_clarification"]) is not bool:
        raise ValueError("语义澄清标记必须为布尔值")
    query, names = value["rewritten_query"], value["item_names"]
    if (not isinstance(query, str) or len(query) > 4000
            or any(0xD800 <= ord(char) <= 0xDFFF for char in query)
            or (value["intent"] in {"product_query", "knowledge_query"} and not query.strip())):
        raise ValueError("改写问题无效或超过长度限制")
    if not isinstance(names, list) or len(names) > 3:
        raise ValueError("商品名必须为最多三项的列表")
    clean_names = []
    for name in names:
        if not isinstance(name, str) or not 0 < len(name) <= 128:
            raise ValueError("商品名必须为 1 至 128 字符的非空字符串")
        normalized = normalize_item_name(name)
        if normalized not in clean_names:
            clean_names.append(normalized)
    logger.info("[validate_understanding] 类型=%s | 操作=%s | 商品数=%d | 语义澄清=%s",
                value["intent"], value["operation"], len(clean_names), value["needs_clarification"])
    result = {"intent": value["intent"], "confidence": float(confidence), "rewritten_query": query.strip(),
            "item_names": clean_names, "operation": value["operation"],
            "needs_clarification": value["needs_clarification"]}
    if original_query is not None:
        return enforce_topic_consistency(original_query, result, dialogue_state or {}, has_history=has_history)
    return result


@log_async_step
async def understand_turn(query: str, history: list, dialogue_state: dict) -> dict:
    """只读理解本轮；无效 JSON/结构最多修复一次，总超时含传输与格式重试。"""
    messages = build_intent_messages(query, history, dialogue_state)
    config = load_intent_config()

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("意图 JSON 含重复字段")
            result[key] = value
        return result

    try:
        async with asyncio.timeout(config.timeout):
            for attempt in range(2):
                logger.info("[understand_turn] 阶段=模型理解 | 格式尝试=%d/2", attempt + 1)
                response = await generate_answer(messages, is_stream=False, config=config)
                try:
                    parsed = json.loads(response, object_pairs_hook=unique_object)
                    return validate_understanding(parsed, original_query=query,
                                                  dialogue_state=dialogue_state, has_history=bool(history))
                except (ValueError, TypeError, RecursionError):
                    if attempt:
                        raise ValueError("意图模型连续返回无效结构") from None
                    logger.warning("[understand_turn] 结构校验未通过 | 将重试一次")
                    # 不把错误响应再送回模型；仅附加固定格式提醒。
                    messages = [*messages, {"role": "user", "content":
                        "请重新理解上述当前问题，只返回系统定义的六字段 JSON 对象，不添加 Markdown 或其他字段。"}]
    except TimeoutError:
        raise ValueError("意图理解超过总时间限制") from None
    raise ValueError("意图理解未产生有效结果")


__all__ = ["understand_turn", "validate_understanding", "load_intent_config"]
