"""查询图的异步联网搜索入口：调用百炼 MCP 并返回本方向的局部状态。"""

import asyncio
from copy import deepcopy
from pathlib import Path
import time
import traceback

from kb.web_search_mcp import extract_web_query, load_web_search_config, search_web_mcp
from state import WorkflowState
from workflow_logging import logger, log_async_step, log_step

NODE_NAME = "node_web_search_mcp"


@log_async_step
async def node_web_search_mcp(state: WorkflowState) -> dict:
    started = time.monotonic()
    query = extract_web_query(state)
    if not query:
        logger.warning("[%s] rewritten_query 缺失或为空 | 结束搜索 | 结果数=0", NODE_NAME)
        return {}

    def update(status: str, chunks=None, code: str = ""):
        branch = {"query": query, "chunks": deepcopy(chunks or []), "status": status,
                  "elapsed_seconds": time.monotonic() - started}
        if code:
            branch["error_code"] = code
        return {"web_search_docs": [{"title": chunk["file_title"], "url": chunk["source_url"],
                                    "snippet": chunk["content"]} for chunk in (chunks or [])],
                "web_chunks": deepcopy(chunks or []), "query_node_trace": [NODE_NAME],
                "retrieval_results": {"web_search": branch}}

    directions = state.get("retrieval_plan", {}).get("enabled_directions", ["web_search"])
    if "web_search" not in directions or state.get("query_execution_mode") == "stub":
        code = "DIRECTION_DISABLED" if "web_search" not in directions else "STUB_NOT_IMPLEMENTED"
        logger.info("[%s] 分支=%s | 跳过外部搜索 | 结果数=0", NODE_NAME, code)
        return update("skipped", code=code)
    stage = "config"
    try:
        config = load_web_search_config()
        if not config.api_key:
            logger.warning("[%s] 未配置搜索密钥 | 结果数=0", NODE_NAME)
            return update("skipped", code="MISSING_CONFIG")
        stage = "search"
        chunks = await search_web_mcp(query, config)
    except asyncio.CancelledError:
        logger.warning("[%s] 搜索已取消 | 阶段=%s | 耗时=%.2fs", NODE_NAME, stage,
                       time.monotonic() - started)
        raise
    except Exception as error:
        positions = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                                for frame in traceback.extract_tb(error.__traceback__))
        logger.error("[%s] 搜索分支失败 | 阶段=%s | 异常类型=%s | 位置=%s | 结果数=0",
                     NODE_NAME, stage, type(error).__name__, positions)
        return update("failed", code="CONFIG_FAILED" if stage == "config" else "SEARCH_FAILED")
    if not chunks:
        logger.info("[%s] 无有效搜索结果 | 清空本方向命中 | 结果数=0", NODE_NAME)
        return update("complete")
    logger.info("[%s] 搜索完成 | 结果数=%d | 输出=web_search_docs,web_chunks,retrieval_results.web_search | 耗时=%.2fs",
                NODE_NAME, len(chunks), time.monotonic() - started)
    return update("complete", chunks)


@log_step
def node_web_search_mcp_sync(state: WorkflowState) -> dict:
    """给普通同步脚本使用；异步主图直接 await 节点，禁止嵌套 asyncio.run。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(node_web_search_mcp(state))
    raise RuntimeError("事件循环已运行，请 await node_web_search_mcp(state)")

