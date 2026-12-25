"""知识图谱查询占位，按用户要求最后实现。"""

from state import WorkflowState
from workflow_logging import log_step
from kb.query_process.nodes import recall_stub, stub_update


@log_step
def node_knowledge_graph(state: WorkflowState) -> dict:
    """仅登记knowledge_graph方向，不连接图数据库。"""
    return stub_update("node_knowledge_graph", **recall_stub(state, "knowledge_graph"))
