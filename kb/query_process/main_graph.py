"""查询主图：意图确认与改写、多路召回、RRF、Rerank和答案输出。"""

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from state import WorkflowState
from workflow_logging import logger, log_step
from kb.query_process.registry import register_query_nodes
from kb.query_process.context import QueryContext
from app.query_process.query_planning import needs_query_plan


@log_step
def create_query_graph() -> StateGraph:
    """返回只完成注册的新构建器；完整连线与编译由 build_query_graph 完成。"""
    builder = StateGraph(WorkflowState, context_schema=QueryContext)
    logger.info("[create_query_graph] 共享状态已初始化 | 类型=WorkflowState")
    register_query_nodes(builder)
    logger.info("[create_query_graph] 节点数=%d | 阶段=初始化与注册 | 尚未连接或编译", len(builder.nodes))
    return builder


@log_step
def route_after_confirmation(state: WorkflowState) -> str | list[str]:
    """前置回答/澄清直达输出；确认明确或显式骨架测试时启动并行召回。"""
    answer = state.get("answer")
    if isinstance(answer, str) and answer.strip():
        logger.info("[route_after_confirmation] 分支=前置回答 | 跳过召回与重排")
        return "node_answer_output"
    intent_status = state.get("intent_status", "pending")
    if intent_status == "needs_clarification":
        logger.info("[route_after_confirmation] 分支=需要澄清 | 跳过召回与重排")
        return "node_answer_output"
    if intent_status == "clear":
        if needs_query_plan(state):
            logger.info("[route_after_confirmation] 分支=复杂查询规划")
            return "node_query_plan"
        logger.info("[route_after_confirmation] 分支=意图明确 | 并行召回数=4")
    elif intent_status == "pending" and state.get("query_execution_mode") == "stub":
        logger.info("[route_after_confirmation] 分支=显式骨架测试 | 并行召回数=4 | 意图尚未识别")
    else:
        raise ValueError("意图未确认或状态无效；骨架流程测试需显式设置 query_execution_mode=stub")
    return ["node_search_embedding", "node_search_embedding_hyde", "node_query_kg", "node_web_search_mcp"]


@log_step
def route_after_query_plan(state: WorkflowState) -> str | list[str]:
    """有效多题走隔离执行器，单题或规划失败回到原有检索链路。"""
    if state["query_plan"]["mode"] in {"parallel", "sequential"}:
        logger.info("[route_after_query_plan] 分支=子查询 | 模式=%s", state["query_plan"]["mode"])
        return "node_execute_query_plan"
    logger.info("[route_after_query_plan] 分支=原有单问题检索")
    return ["node_search_embedding", "node_search_embedding_hyde", "node_query_kg", "node_web_search_mcp"]


@log_step
def build_query_graph() -> CompiledStateGraph:
    """编译查询图；连接四路召回，检索执行模式由共享状态决定。"""
    builder = create_query_graph()
    builder.add_edge(START, "node_item_name_confirm")
    builder.add_conditional_edges(
        "node_item_name_confirm",
        route_after_confirmation,
        {name: name for name in (
            "node_search_embedding", "node_search_embedding_hyde", "node_query_kg",
            "node_web_search_mcp", "node_answer_output", "node_query_plan"
        )},
    )
    builder.add_conditional_edges("node_query_plan", route_after_query_plan,
        {name: name for name in ("node_execute_query_plan", "node_search_embedding",
            "node_search_embedding_hyde", "node_query_kg", "node_web_search_mcp")})
    builder.add_edge("node_execute_query_plan", "node_answer_output")
    # 列表起点表示等待全部上游完成，避免多个单独边导致下游重复或过早运行。
    builder.add_edge(["node_search_embedding", "node_search_embedding_hyde", "node_query_kg"], "node_rrf")
    builder.add_edge(["node_rrf", "node_web_search_mcp"], "node_rerank")
    builder.add_edge("node_rerank", "node_answer_output")
    builder.add_edge("node_answer_output", END)
    logger.info("[build_query_graph] 连线完成 | 条件分流=1 | 汇合点=2 | 本地召回数=3 | HyDE=已接入")
    graph = builder.compile()
    logger.info("[build_query_graph] 编译完成 | 节点数=%d | 模式由共享状态决定 | 执行方式=ainvoke/astream",
                len(builder.nodes))
    return graph
