"""查询节点骨架：只记录日志和返回占位状态，不调用外部服务。"""

from copy import deepcopy

from state import WorkflowState
from workflow_logging import logger, log_step


def stub_update(node_name: str, **updates) -> dict:
    """附加本节点执行轨迹，不复制或输出完整输入状态。"""
    logger.info("[query_stub] 节点=%s | 模式=stub | 尚未执行真实业务", node_name)
    return {**updates, "query_node_trace": [node_name]}


def recall_stub(state: WorkflowState, direction: str) -> dict:
    """构造单方向 skipped 结果，区分未实现与计划禁用。"""
    enabled = direction in state.get("retrieval_plan", {}).get("enabled_directions", [direction])
    code = "STUB_NOT_IMPLEMENTED" if enabled else "DIRECTION_DISABLED"
    logger.info("[recall_stub] 方向=%s | 启用=%s | 状态=skipped | 结果数=0", direction, enabled)
    return {"retrieval_results": {direction: {
        "query": state.get("rewritten_question") or state["original_question"],
        "chunks": [], "status": "skipped", "error_code": code,
    }}}


@log_step
def node_load_history(state: WorkflowState) -> dict:
    """接收入口提供的历史快照，暂不读取数据库。"""
    history = state.get("chat_history", [])
    logger.info("[node_load_history] 历史消息数=%d", len(history))
    return stub_update("load_history", chat_history=deepcopy(history))


@log_step
def node_confirm_subject(state: WorkflowState) -> dict:
    """主体与意图识别占位，保持 pending，不假定问题意图明确。"""
    return stub_update("confirm_subject", intent_status="pending", intent_summary="",
                       entity_candidates=[], confirmed_entities=[])


@log_step
def node_clarify(state: WorkflowState) -> dict:
    """澄清问题生成占位；不判断分支、不增加澄清轮次。"""
    return stub_update("clarify", clarification_question="")


@log_step
def node_rewrite_query(state: WorkflowState) -> dict:
    """原问题原样透传，暂不生成改写内容。"""
    return stub_update("rewrite_query", rewritten_question=state["original_question"])


@log_step
def node_question_vector(state: WorkflowState) -> dict:
    """问题向量查询占位，不生成向量、不访问 Milvus。"""
    return stub_update("question_vector", **recall_stub(state, "question_vector"))


@log_step
def node_generate_hypothetical(state: WorkflowState) -> dict:
    """HyDE 生成占位，保留空字符串而不伪造假设答案。"""
    return stub_update("generate_hypothetical", hypothetical_answer="")


@log_step
def node_hyde_vector(state: WorkflowState) -> dict:
    """假设答案向量查询占位。"""
    return stub_update("hyde_vector", **recall_stub(state, "hyde_vector"))


@log_step
def node_web_search(state: WorkflowState) -> dict:
    """网络搜索占位，不访问互联网。"""
    return stub_update("web_search", **recall_stub(state, "web_search"))


@log_step
def node_align_entities(state: WorkflowState) -> dict:
    """实体对齐占位，不把未识别的主体当作已对齐实体。"""
    return stub_update("align_entities", confirmed_entities=deepcopy(state.get("confirmed_entities", [])))


@log_step
def node_knowledge_graph(state: WorkflowState) -> dict:
    """知识图谱查询占位。"""
    return stub_update("knowledge_graph", **recall_stub(state, "knowledge_graph"))


@log_step
def node_rrf_fusion(state: WorkflowState) -> dict:
    """RRF融合占位，不执行汇合调度、评分或去重。"""
    logger.info("[node_rrf_fusion] 已有分支数=%d | 输出候选=0", len(state.get("retrieval_results", {})))
    return stub_update("rrf_fusion", retrieved_chunks=[])


@log_step
def node_rerank(state: WorkflowState) -> dict:
    """重排与动态 TopK 占位，不加载重排模型。"""
    logger.info("[node_rerank] 输入候选=%d | 输出候选=0", len(state.get("retrieved_chunks", [])))
    return stub_update("rerank", reranked_chunks=[])


@log_step
def node_build_context(state: WorkflowState) -> dict:
    """上下文构建占位，不拼接虚构证据。"""
    return stub_update("build_context", context_chunks=[])


@log_step
def node_generate_answer(state: WorkflowState) -> dict:
    """返回空回答及stub标记，不能被当作真实回答生成成功。"""
    return stub_update("generate_answer", answer="", answer_citations=[], answer_status="stub",
                       query_execution_mode="stub", retrieval_status="stub_complete")
