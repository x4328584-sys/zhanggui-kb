"""兼容 Chat Completions 的异步答案生成：真实流式、有限重试与安全日志。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import json
import math
import os
import threading
from pathlib import Path
import time
from urllib.parse import urlsplit

from dotenv import load_dotenv
import httpx

from workflow_logging import logger, log_async_step, log_step

ROOT = Path(__file__).resolve().parents[2]
MAX_RESPONSE_CHARS = 2_000_000
DeltaCallback = Callable[[str], Awaitable[None]]

# 只缓存只读信任配置。连接、Cookie、鉴权头和流仍由每次请求独立管理。
_tls_lock = threading.Lock()
_tls_state = None


def _load_tls(key):
    global _tls_state
    with _tls_lock:
        if _tls_state is None or _tls_state[0] != key:
            _tls_state = (key, httpx.create_ssl_context(verify=True, trust_env=True))
        return _tls_state[1]


async def model_tls():
    key = (os.getenv("SSL_CERT_FILE"), os.getenv("SSL_CERT_DIR"))
    current = _tls_state
    if current is not None and current[0] == key:
        return current[1]
    return await asyncio.to_thread(_load_tls, key)


@dataclass(frozen=True)
class AnswerConfig:
    """独立答案模型配置；repr 不包含模型名、服务地址或密钥。"""

    model: str = field(repr=False)
    base_url: str = field(repr=False)
    api_key: str = field(repr=False)
    temperature: float = 0.1
    timeout: float = 60
    max_tokens: int = 2048
    max_chars: int = 12000
    max_attempts: int = 2

    def __post_init__(self):
        if not isinstance(self.model, str) or not self.model.strip() or len(self.model) > 200:
            raise ValueError("答案模型名称无效")
        if (not isinstance(self.api_key, str) or not self.api_key
                or any(character.isspace() for character in self.api_key)):
            raise ValueError("答案模型密钥未配置或格式无效")
        if not isinstance(self.base_url, str):
            raise ValueError("答案模型服务地址无效")
        try:
            parsed = urlsplit(self.base_url)
            valid_url = (parsed.scheme in {"http", "https"} and parsed.hostname
                         and not parsed.username and not parsed.password
                         and not parsed.query and not parsed.fragment
                         and not any(character.isspace() for character in self.base_url))
            parsed.port
        except ValueError:
            valid_url = False
        if not valid_url:
            raise ValueError("答案模型地址必须是无凭据和查询参数的 HTTP/HTTPS API 根地址")
        for value, lower, upper, name in (
            (self.temperature, 0, 2, "temperature"), (self.timeout, 1, 300, "timeout"),
        ):
            if (type(value) not in {float, int} or not lower <= value <= upper
                    or not math.isfinite(value)):
                raise ValueError(f"答案模型 {name} 配置无效")
        for value, lower, upper, name in (
            (self.max_tokens, 1, 8192, "max_tokens"),
            (self.max_chars, 1, 12000, "max_chars"),
            (self.max_attempts, 1, 3, "max_attempts"),
        ):
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"答案模型 {name} 配置无效")


@log_step
def load_answer_config() -> AnswerConfig:
    """读取答案专用环境变量；空值回退共享模型配置，禁止打印配置原文。"""
    load_dotenv(ROOT / ".env", override=False)
    env = lambda name: (os.getenv(name) or "").strip()
    try:
        return AnswerConfig(
            model=env("ANSWER_LLM_MODEL") or env("LLM_DEFAULT_MODEL") or "qwen-flash",
            base_url=env("ANSWER_LLM_BASE_URL") or env("OPENAI_API_BASE"),
            api_key=env("ANSWER_LLM_API_KEY") or env("OPENAI_API_KEY"),
            temperature=float(env("ANSWER_LLM_TEMPERATURE") or env("LLM_DEFAULT_TEMPERATURE") or "0.1"),
            timeout=float(env("ANSWER_LLM_TIMEOUT") or "60"),
            max_tokens=int(env("ANSWER_LLM_MAX_TOKENS") or "2048"),
            max_chars=int(env("ANSWER_LLM_MAX_CHARS") or "12000"),
            max_attempts=int(env("ANSWER_LLM_MAX_ATTEMPTS") or "2"),
        )
    except (TypeError, ValueError):
        raise ValueError("答案模型配置缺失或无效，请检查 ANSWER_LLM_* 与共享文本模型配置") from None


class _DeltaBuffer:
    """将真实增量合并为 32～64 字符的小块；最终不足 32 字符也会发送。"""

    def __init__(self, callback: DeltaCallback | None):
        self.callback = callback
        self.pending = ""
        self.delivered = False
        self.last_flush = time.monotonic()
        self.events = 0

    async def append(self, text: str):
        if self.callback is None:
            return
        self.pending += text
        while len(self.pending) >= 64:
            await self._emit(64)
        if len(self.pending) >= 32 and time.monotonic() - self.last_flush >= 0.05:
            await self._emit(len(self.pending))

    async def _emit(self, count: int):
        text, self.pending = self.pending[:count], self.pending[count:]
        # 回调可能已经写入前端后才抛错；调用前置位，禁止重试重复可见文本。
        self.delivered = True
        await self.callback(text)
        self.events += 1
        self.last_flush = time.monotonic()

    async def flush(self):
        if self.callback is not None and self.pending:
            await self._emit(len(self.pending))


def _decode_json(data: str) -> dict:
    try:
        value = json.loads(data)
    except (ValueError, TypeError):
        raise ValueError("答案模型返回了无效 JSON") from None
    if not isinstance(value, dict) or value.get("error"):
        raise ValueError("答案模型返回了无效响应")
    return value


def _answer_text(content, config: AnswerConfig) -> str:
    if (not isinstance(content, str) or not content.strip() or len(content) > config.max_chars
            or "<think>" in content.lower() or "</think>" in content.lower()):
        raise ValueError("答案正文为空、超出限制或包含思考内容")
    return content


async def _read_answer_once(messages: list[dict], config: AnswerConfig, is_stream: bool,
                            buffer: _DeltaBuffer) -> str:
    """单次请求没有隐式重试；响应和客户端始终在同一协程内关闭。"""
    payload = {"model": config.model, "messages": messages, "temperature": config.temperature,
               "max_tokens": config.max_tokens, "stream": is_stream, "n": 1}
    from app.query_process.manual_metrics import current
    meter = current.get()
    if meter and "model_start_ms" not in meter.values:
        meter = None
    if is_stream and meter and meter.request_usage:
        payload["stream_options"] = {"include_usage": True}
    if config.model.lower().startswith("qwen"):
        payload["enable_thinking"] = False
    headers = {"Authorization": "Bearer " + config.api_key,
               "Accept": "text/event-stream" if is_stream else "application/json"}
    async with httpx.AsyncClient(
        verify=await model_tls(),
        timeout=httpx.Timeout(config.timeout, connect=min(config.timeout, 10)),
        follow_redirects=False,
    ) as client:
        async with client.stream("POST", config.base_url.rstrip("/") + "/chat/completions",
                                 headers=headers, json=payload) as response:
            response.raise_for_status()
            if not is_stream:
                raw, size = [], 0
                async for part in response.aiter_bytes():
                    size += len(part)
                    if size > MAX_RESPONSE_CHARS:
                        raise ValueError("答案模型响应过大")
                    raw.append(part)
                try:
                    value = _decode_json(b"".join(raw).decode("utf-8"))
                except UnicodeDecodeError:
                    raise ValueError("答案模型响应编码无效") from None
                choices = value.get("choices")
                if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                    raise ValueError("答案模型 choices 结构无效")
                choice, message = choices[0], choices[0].get("message")
                if (choice.get("finish_reason") != "stop" or not isinstance(message, dict)
                        or message.get("role") != "assistant" or message.get("tool_calls")
                        or message.get("function_call") or message.get("refusal")):
                    raise ValueError("答案模型没有返回完整正文")
                return _answer_text(message.get("content"), config)

            if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/event-stream":
                raise ValueError("答案模型未返回 SSE 流式响应")
            event_data, fragments, total, raw_size = [], [], 0, 0
            stopped, done, text_tail = False, False, ""

            async def consume_event(data: str):
                nonlocal stopped, done, total, text_tail
                if data.strip() == "[DONE]":
                    if not stopped:
                        raise ValueError("答案流结束前没有完整 stop 标记")
                    done = True
                    return
                value = _decode_json(data)
                if meter:
                    meter.usage(value.get("usage"))
                choices = value.get("choices")
                if choices == [] and isinstance(value.get("usage"), dict):
                    return
                if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
                    raise ValueError("答案流 choices 结构无效")
                choice = choices[0]
                if type(choice.get("index", 0)) is not int or choice.get("index", 0) != 0:
                    raise ValueError("答案流返回了意外的候选序号")
                delta, finish = choice.get("delta"), choice.get("finish_reason")
                if not isinstance(delta, dict) or delta.get("role") not in (None, "assistant") or delta.get("refusal"):
                    raise ValueError("答案流 delta 结构无效")
                if finish not in (None, "stop"):
                    raise ValueError("答案流被截断或没有正常完成")
                text = delta.get("content")
                if text is not None and not isinstance(text, str):
                    raise ValueError("答案流正文类型无效")
                if stopped and (text or finish is not None):
                    raise ValueError("答案流在 stop 后仍返回正文或结束标记")
                # reasoning_content/tool_calls/function_call 等字段不进入正文或前端。
                if text:
                    if meter and text.strip():
                        meter.mark("model_first_ms")
                    total += len(text)
                    if total > config.max_chars:
                        raise ValueError("答案流正文超出长度上限")
                    fragments.append(text)
                    tail = (text_tail + text).lower()
                    if "<think>" in tail or "</think>" in tail:
                        raise ValueError("答案流正文包含思考内容")
                    text_tail = tail[-8:]
                    await buffer.append(text)
                if finish == "stop":
                    stopped = True

            async for line in response.aiter_lines():
                raw_size += len(line)
                if raw_size > MAX_RESPONSE_CHARS:
                    raise ValueError("答案模型流式响应过大")
                if line == "":
                    if event_data:
                        await consume_event("\n".join(event_data))
                        event_data = []
                        if done:
                            break
                elif line.startswith("data:"):
                    data = line[5:]
                    event_data.append(data[1:] if data.startswith(" ") else data)
                elif line.startswith(":") or line.startswith(("event:", "id:", "retry:")):
                    continue
                else:
                    raise ValueError("答案模型 SSE 行格式无效")
            if event_data and not done:
                await consume_event("\n".join(event_data))
            if not stopped:
                raise ValueError("答案流在完整 stop 前中断")
            answer = _answer_text("".join(fragments), config)
            await buffer.flush()
            return answer


def _retryable(error: Exception) -> bool:
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {408, 425, 429, 500, 502, 503, 504}
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError))


async def _report_wait(started: float):
    while True:
        await asyncio.sleep(15)
        logger.info("[generate_answer] 等待答案服务 | 耗时=%.1fs", time.monotonic() - started)


@log_async_step
async def generate_answer(messages: list[dict], *, is_stream: bool,
                          emit_delta: DeltaCallback | None = None, config: AnswerConfig | None = None) -> str:
    """生成完整答案；仅首次可见输出前重试临时故障，不负责 final 或历史存储。"""
    if (not isinstance(messages, list) or not 1 <= len(messages) <= 200
            or any(not isinstance(message, dict) or not isinstance(message.get("role"), str)
                   or message["role"] not in {"system", "user", "assistant"}
                   or not isinstance(message.get("content"), str) or not message["content"].strip()
                   for message in messages)
            or sum(len(message["content"]) for message in messages) > 128000):
        raise ValueError("答案模型消息列表无效或超出长度上限")
    if type(is_stream) is not bool or emit_delta is not None and not callable(emit_delta):
        raise ValueError("答案模型流式参数无效")
    config = config if config is not None else load_answer_config()
    if not isinstance(config, AnswerConfig):
        raise ValueError("答案模型配置类型无效")
    inputs = [{"role": message["role"], "content": message["content"]} for message in messages]
    logger.info("[generate_answer] 开始请求 | 流式=%s | 消息数=%d | 最大token=%d | 总时限=%.1fs",
                is_stream, len(inputs), config.max_tokens, config.timeout)
    reporter = asyncio.create_task(_report_wait(time.monotonic()))
    try:
        async with asyncio.timeout(config.timeout):
            for attempt in range(1, config.max_attempts + 1):
                buffer = _DeltaBuffer(emit_delta if is_stream else None)
                try:
                    answer = await _read_answer_once(inputs, config, is_stream, buffer)
                    logger.info("[generate_answer] 完整答案就绪 | 字符数=%d | 增量事件=%d | 尝试=%d",
                                len(answer), buffer.events, attempt)
                    return answer
                except Exception as error:
                    if buffer.delivered or attempt == config.max_attempts or not _retryable(error):
                        raise
                    logger.warning("[generate_answer] 首次输出前遇到临时故障 | 尝试=%d/%d | 异常类型=%s | 即将重试",
                                   attempt, config.max_attempts, type(error).__name__)
                    await asyncio.sleep(min(0.5 * 2 ** (attempt - 1), 2))
    except asyncio.CancelledError:
        logger.warning("[generate_answer] 请求已取消 | 正在释放答案连接")
        raise
    finally:
        reporter.cancel()
        try:
            await reporter
        except asyncio.CancelledError:
            pass
        logger.info("[generate_answer] 请求流程退出 | 连接与等待任务已释放")


__all__ = ["AnswerConfig", "load_answer_config", "generate_answer"]
