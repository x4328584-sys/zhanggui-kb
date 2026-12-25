"""子查询执行入口；事件与历史仍由父查询统一管理。"""
from langgraph.runtime import Runtime

from app.query_process.query_execution import execute_query_plan
from kb.query_process.context import QueryContext
from state import WorkflowState
from workflow_logging import log_async_step, logger


@log_async_step
async def node_execute_query_plan(state: WorkflowState, runtime: Runtime[QueryContext] | None = None) -> dict:
    if state.get("query_execution_mode") == "stub":
        logger.info("[node_execute_query_plan] 分支=显式骨架 | 跳过真实子查询")
        return {"query_node_trace": ["node_execute_query_plan"], "subquery_results": {},
                "evidence_coverage": {}, "query_round": 0, "reranked_docs": [], "reranked_chunks": []}
    context = runtime.context if runtime is not None else None
    return await execute_query_plan(state, emit=context.emit if context else None)
