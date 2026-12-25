"""百炼 EnhancedSearch MCP 客户端：只搜索，不执行网页返回的指令。"""

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import timedelta
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import time
from urllib.parse import urlsplit, urlunsplit

from dotenv import load_dotenv
import httpx
from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from state import RetrievedChunk
from workflow_logging import logger, log_async_step, log_step

DEFAULT_URL = "https://dashscope.aliyuncs.com/api/v1/mcps/EnhancedSearch/mcp"
_active_mcp = ContextVar("web_search_mcp_logging", default=False)


class _SDKLogFilter(logging.Filter):
    """SDK 会在 DEBUG/异常时输出报文；当前调用统一由项目安全日志代替。"""

    def filter(self, record):
        is_mcp = record.name.startswith("mcp.") or "/mcp/" in record.pathname.replace("\\", "/")
        return not (_active_mcp.get() and is_mcp)


_sdk_filter = _SDKLogFilter()
logging.getLogger("mcp.client.streamable_http").addFilter(_sdk_filter)
logging.getLogger().addFilter(_sdk_filter)


@dataclass(frozen=True)
class WebSearchConfig:
    api_key: str = field(repr=False)
    url: str = DEFAULT_URL
    tool_name: str = "search_pro"
    timeout: float = 30
    max_attempts: int = 2
    top_k: int = 5

    def __post_init__(self):
        parsed = urlsplit(self.url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or not parsed.path.endswith("/mcp")):
            raise ValueError("MCP 地址必须是无凭据、查询参数和片段的 HTTPS /mcp 地址")
        if not isinstance(self.api_key, str) or any(ch.isspace() for ch in self.api_key):
            raise ValueError("搜索密钥格式无效")
        if not isinstance(self.tool_name, str) or not self.tool_name.strip():
            raise ValueError("搜索工具名不能为空")
        if not math.isfinite(self.timeout) or not 1 <= self.timeout <= 60:
            raise ValueError("WEB_SEARCH_TIMEOUT 必须为 1 至 60 秒")
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 3:
            raise ValueError("WEB_SEARCH_MAX_ATTEMPTS 必须为 1 至 3")
        if type(self.top_k) is not int or not 1 <= self.top_k <= 10:
            raise ValueError("WEB_SEARCH_TOP_K 必须为 1 至 10")


@log_step
def load_web_search_config() -> WebSearchConfig:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    return WebSearchConfig(
        api_key=os.getenv("DASHSCOPE_API_KEY", "").strip(),
        url=os.getenv("WEB_SEARCH_MCP_URL") or DEFAULT_URL,
        tool_name=os.getenv("WEB_SEARCH_MCP_TOOL") or "search_pro",
        timeout=float(os.getenv("WEB_SEARCH_TIMEOUT") or "30"),
        max_attempts=int(os.getenv("WEB_SEARCH_MAX_ATTEMPTS") or "2"),
        top_k=int(os.getenv("WEB_SEARCH_TOP_K") or "5"),
    )


@log_step
def extract_web_query(state: dict) -> str:
    """只接受 rewritten_query；缺失/空值直接结束，不回退到原始问题。"""
    query = state.get("rewritten_query")
    if query is None:
        return ""
    if not isinstance(query, str):
        raise ValueError("rewritten_query 必须为字符串")
    # 长度由工具 schema 在真实调用前校验；骨架模式不受服务长度限制。
    return query.strip()


@log_step
def normalize_web_results(result, top_k: int = 5) -> list[RetrievedChunk]:
    """读取 MCP JSON pages，校验网页并去重，保持搜索排名，不虚构相关性分数。"""
    if type(top_k) is not int or not 1 <= top_k <= 10:
        raise ValueError("搜索结果上限无效")
    if result.isError:
        raise ValueError("MCP 搜索工具返回失败")
    payload = result.structuredContent
    if payload is None:
        if len(result.content) != 1 or result.content[0].type != "text":
            raise ValueError("MCP 搜索响应需要单个 JSON 文本")
        text = result.content[0].text
        if len(text) > 2_000_000:
            raise ValueError("MCP 搜索响应超出大小上限")
        payload = json.loads(text)
    if not isinstance(payload, dict) or not isinstance(payload.get("pages"), list):
        raise ValueError("MCP 搜索响应缺少 pages 列表")
    if "status" in payload and payload["status"] not in (0, 200, "ok", "success"):
        raise ValueError("联网搜索服务返回失败状态")
    pages = payload["pages"]
    if len(pages) > 100:
        raise ValueError("MCP 搜索结果数量异常")
    chunks, seen, invalid, duplicates = [], set(), 0, 0
    for rank, page in enumerate(pages, 1):
        if not isinstance(page, dict):
            invalid += 1
            continue
        title, snippet, url = (page.get(key).strip() if isinstance(page.get(key), str) else None
                               for key in ("title", "snippet", "url"))
        if (not all(isinstance(value, str) and value.strip() for value in (title, snippet, url))
                or len(url) > 8192 or any(ch.isspace() for ch in url)):
            invalid += 1
            continue
        try:
            parsed = urlsplit(url)
            valid = (parsed.scheme in {"https", "http"} and parsed.hostname
                     and not parsed.username and not parsed.password)
            parsed.port  # 也校验非法端口，防止生成不可用的引用。
        except ValueError:
            valid = False
        if not valid:
            invalid += 1
            continue
        canonical = urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path, parsed.query, ""))
        content = snippet[:8000].strip()
        key = (canonical, content)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        chunks.append({
            "evidence_id": "web:" + hashlib.sha256((canonical + "\0" + content).encode("utf-8")).hexdigest(),
            "source_type": "web", "file_title": title[:500].strip(),
            "content": content, "source_url": url,
            "retrieval_directions": ["web_search"], "source_ranks": {"web_search": rank},
        })
    if invalid:
        logger.warning("[normalize_web_results] 已跳过无效条目 | 数量=%d", invalid)
    logger.info("[normalize_web_results] 原始数=%d | 去重数=%d | 返回数=%d",
                len(pages), duplicates, min(len(chunks), top_k))
    return chunks[:top_k]


def _retryable(error: Exception) -> bool:
    if isinstance(error, BaseExceptionGroup):
        return all(_retryable(child) for child in error.exceptions)
    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code in {408, 429, 500, 502, 503, 504}
    return isinstance(error, (httpx.TimeoutException, httpx.NetworkError))


@log_async_step
async def _call_search_once(query: str, config: WebSearchConfig):
    """会话由单个协程打开与关闭；只调用配置的搜索工具，禁用跨域重定向。"""
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer " + config.api_key},
        timeout=httpx.Timeout(config.timeout, connect=min(10, config.timeout)),
        follow_redirects=False,
    ) as http:
        async with streamable_http_client(config.url, http_client=http) as (read, write, _):
            async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=config.timeout)) as session:
                logger.info("[_call_search_once] 阶段=连接与初始化")
                await session.initialize()
                tools = (await session.list_tools()).tools
                matches = [tool for tool in tools if tool.name == config.tool_name]
                if len(matches) != 1:
                    raise ValueError("配置的 MCP 搜索工具不存在或不唯一")
                schema = matches[0].inputSchema
                # 不解析外部引用，避免验证远端 schema 时额外访问网络。
                if '"$ref"' in json.dumps(schema):
                    raise ValueError("搜索工具参数 schema 不支持外部引用")
                Draft202012Validator.check_schema(schema)
                Draft202012Validator(schema).validate({"query": query})
                logger.info("[_call_search_once] 阶段=执行搜索 | 查询字符数=%d", len(query))
                return await session.call_tool(config.tool_name, {"query": query})


async def _report_wait(started: float):
    while True:
        await asyncio.sleep(10)
        logger.info("[search_web_mcp] 等待搜索服务 | 耗时=%.1fs", time.monotonic() - started)


@log_async_step
async def search_web_mcp(query: str, config: WebSearchConfig) -> list[RetrievedChunk]:
    """总时限覆盖初始化、搜索、重试与退避；取消继续向上传播。"""
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 500:
        raise ValueError("联网搜索问题必须为 2 至 500 字符")
    if not config.api_key:
        raise ValueError("未配置搜索密钥")
    token = _active_mcp.set(True)
    reporter = asyncio.create_task(_report_wait(time.monotonic()))
    try:
        async with asyncio.timeout(config.timeout):
            for attempt in range(1, config.max_attempts + 1):
                try:
                    result = await _call_search_once(query.strip(), config)
                    return normalize_web_results(result, config.top_k)
                except Exception as error:
                    if attempt == config.max_attempts or not _retryable(error):
                        raise
                    logger.warning("[search_web_mcp] 临时连接失败 | 尝试=%d/%d | 异常类型=%s | 即将重试",
                                   attempt, config.max_attempts, type(error).__name__)
                    await asyncio.sleep(min(2 ** (attempt - 1), 4))
    finally:
        reporter.cancel()
        try:
            await reporter
        except asyncio.CancelledError:
            pass
        _active_mcp.reset(token)
        logger.info("[search_web_mcp] MCP 会话流程已退出 | 等待任务已清理")

