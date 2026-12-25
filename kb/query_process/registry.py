"""只登记查询节点，不添加边、不编译或运行主图。"""

from langgraph.graph import StateGraph

from state import WorkflowState
from workflow_logging import logger, log_async_step, log_step
from kb.query_process.node_item_name_confirm import node_item_name_confirm
from kb.query_process.node_search_embedding import node_search_embedding
from app.query_process.agent.nodes.node_search_embedding_hyde import node_search_embedding_hyde_async
from kb.query_process.node_web_search_mcp import node_web_search_mcp
from kb.query_process.node_query_kg import node_query_kg
from app.query_process.agent.nodes.node_rrf import node_rrf_async
from kb.query_process.node_rerank import node_rerank
from kb.query_process.node_answer_output import node_answer_output
from app.query_process.agent.nodes.node_query_plan import node_query_plan
from app.query_process.agent.nodes.node_execute_query_plan import node_execute_query_plan
from app.query_process.tuning import current_query_tuning


@log_async_step
async def node_search_embedding_hyde(state: WorkflowState) -> dict:
    if getattr(current_query_tuning(), "adaptive_hyde", False):
        from app.query_process.latency import deferred_term, record
        if deferred_term(state):
            from app.query_process.agent.nodes.node_search_embedding_hyde import _HydeCall
            record("hyde_deferred")
            return _HydeCall(state).empty("AWAIT_PRIMARY")
    return await node_search_embedding_hyde_async(state)


async def _fuse(state: WorkflowState) -> dict:
    """三路汇合后才可读原问命中。必要时补一次 HyDE，仍只融合与重排一次。"""
    branches = state.get("retrieval_results", {})
    hyde = branches.get("hyde_vector", {})
    if (not getattr(current_query_tuning(), "adaptive_hyde", False)
            or hyde.get("error_code") != "AWAIT_PRIMARY"):
        return await node_rrf_async(state)
    from app.query_process.latency import deferred_term, literal_hit, record
    if literal_hit(state, deferred_term(state)):
        record("hyde_saved")
        return {**await node_rrf_async(state), "retrieval_results": {
            "hyde_vector": {**hyde, "error_code": "PRIMARY_LITERAL_HIT"}}}
    record("hyde_resumed")
    extra = await node_search_embedding_hyde_async(state)
    merged = {**state, **extra, "retrieval_results": {**branches, **extra["retrieval_results"]}}
    # query_node_trace 已在第一轮记录 HyDE，此处只新增 RRF，保留补查结果与原始来源。
    return {**extra, **await node_rrf_async(merged)}


async def _kg(state: WorkflowState) -> dict:
    # 当前只构造占位更新。接入真实图谱后需要异步驱动或独立卸载 I/O。
    return node_query_kg(state)


def get_query_node_registry() -> dict:
    """返回独立注册表；重复列出的向量查询只保留一次，图谱暂用占位。"""
    return {
        "node_item_name_confirm": node_item_name_confirm,
        "node_search_embedding": node_search_embedding,
        "node_search_embedding_hyde": node_search_embedding_hyde,
        "node_web_search_mcp": node_web_search_mcp,
        "node_query_kg": _kg,
        "node_rrf": _fuse,
        "node_rerank": node_rerank,
        "node_answer_output": node_answer_output,
        "node_query_plan": node_query_plan,
        "node_execute_query_plan": node_execute_query_plan,
    }


@log_step
def register_query_nodes(builder: StateGraph) -> StateGraph:
    """向已有StateGraph登记节点，预检重名避免部分重复注册。"""
    if not isinstance(builder, StateGraph) or builder.state_schema is not WorkflowState:
        raise ValueError("查询节点必须注册到使用 WorkflowState 的 StateGraph")
    registry = get_query_node_registry()
    if set(registry) & set(builder.nodes):
        raise ValueError("查询节点已注册或存在同名节点")
    for name, function in registry.items():
        builder.add_node(name, function, input_schema=WorkflowState)
    logger.info("[register_query_nodes] 登记节点数=%d | 查询规划=按需 | 图谱=占位 | 主图未串联", len(registry))
    return builder
