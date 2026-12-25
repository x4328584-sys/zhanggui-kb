"""知识图谱查询节点骨架，真实图谱查询最后实现。"""

from state import WorkflowState
from workflow_logging import logger, log_step
from kb.query_process.nodes import recall_stub, stub_update


@log_step
def node_query_kg(state: WorkflowState) -> dict:
    """返回 knowledge_graph 方向的占位局部更新，不修改传入状态。"""
    if state.get("query_execution_mode") == "stub":
        return stub_update("node_query_kg", **recall_stub(state, "knowledge_graph"))
    logger.info("[node_query_kg] 图谱业务未接入 | 状态=skipped | 保留汇合占位 | 结果数=0")
    return {"query_node_trace": ["node_query_kg"], **recall_stub(state, "knowledge_graph")}
