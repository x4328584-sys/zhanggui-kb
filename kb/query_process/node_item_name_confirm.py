"""意图确认与改写：轻量多轮上下文、主体对齐、澄清和历史同步。"""

import re

from langgraph.runtime import Runtime

from state import WorkflowState
from workflow_logging import logger, log_async_step
from kb.history import HistoryUnavailable
from kb.query_process.context import HistoryWriter, QueryContext
from kb.query_process.nodes import stub_update
from app.query_process.dialogue.engine import process_dialogue_turn, recognize_control
from app.query_process.tuning import current_query_tuning


def manual_scope(query, pending=None):
    """限定用户要求的资料范围。只移除网页方向，不给已有计划新增权限。"""
    if pending and pending.get("pending_type") != "memory":
        action = recognize_control(query, pending) or {}
        if action.get("intent") in ("select", "resume"):
            query = pending["question"]
    text = re.sub(r"\s+", "", query)
    if re.search(r"(?:不要|别|禁止|无需|不用|不许|不允许)(?:再)?(?:联网|上网|查网|搜网|"
                 r"(?:使用|访问|查询|搜索|参考|检索)(?:外网|互联网|网络|网页|网上|官网))|"
                 r"(?:只|仅)(?:能|允许|需要)?(?:限于?|根据|按|看|用|依据|查|参考|从|使用).{0,12}"
                 r"(?:说明书|手册|知识库|本地)", text):
        return "local_only"
    if re.search(r"(?:联网|上网|网上|全网|官网|网页|在线)(?:再|帮我|也|去|进行)?(?:搜|查|找|核实|确认|核对|检索)|"
                 r"(?:搜|查|找|结合|参考|对照|比较|对比|核对).{0,6}(?:官网|网页|网上|全网)|"
                 r"最新|实时|(?:说明书|手册).{0,6}(?:下载|链接)|(?:下载|哪[里儿]找).{0,6}(?:说明书|手册)", text):
        return ""
    if re.search(r"说明书|手册|知识库", text):
        return "manual"
    if re.search(r"联网(?:之?[前后]|时|成功|失败|状态|设置|方式|步骤|操作)|"
                 r"(?:首次|初次|自动|无法|怎么|如何|不能|支持|需要)联网", text):
        return "device_network"
    return ""


@log_async_step
async def persist_confirmation_history(state: WorkflowState, updates: dict,
                                       history_store: HistoryWriter | None) -> bool:
    """按同轮任务ID回填用户消息，保留原问题并保存改写/主体，不新增重复行。"""
    if history_store is None or not history_store.configured:
        logger.info("[persist_confirmation_history] 分支=未注入可用历史存储 | 本次跳过保存")
        return False
    session_id, task_id = state.get("session_id"), state.get("task_id")
    if not isinstance(session_id, str) or not session_id.strip() or not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("保存历史需要有效的session_id和task_id")
    entities = updates.get("confirmed_entities", state.get("confirmed_entities", []))
    names = updates.get("item_names", list(dict.fromkeys(entity["name"] for entity in entities
                 if isinstance(entity, dict) and isinstance(entity.get("name"), str)
                 and entity["name"].strip()))[:50])
    try:
        await history_store.update_user_context(session_id, task_id,
            text=state.get("original_query", state.get("original_question", "")),
            rewritten_query=updates.get("rewritten_query", updates.get("rewritten_question", state.get("rewritten_question", ""))),
            item_names=names)
    except Exception as error:
        # 原始异常由底层工具记录类型和代码位置，响应只携带安全失败分类。
        logger.error("[persist_confirmation_history] 保存失败 | 类型=%s", type(error).__name__)
        raise HistoryUnavailable("确认节点历史保存失败") from None
    logger.info("[persist_confirmation_history] 保存完成 | 会话=%s | 任务=%s | 用户消息数=1 | 主体数=%d",
                session_id, task_id, len(names))
    return True


@log_async_step
async def node_item_name_confirm(state: WorkflowState,
                                 runtime: Runtime[QueryContext] | None = None) -> dict:
    """问候/追问直达答案，确认明确后进入原有多路召回；不原地修改输入。"""
    query = state.get("original_query", state.get("original_question", ""))
    mode = state.get("query_execution_mode", "live")
    if mode not in {"live", "stub"}:
        raise ValueError("查询执行模式无效")
    logger.info("[node_item_name_confirm] 开始 | 历史消息数=%d | 模式=%s", len(state.get("chat_history", [])), mode)
    if mode == "stub":
        updates = stub_update("node_item_name_confirm", rewritten_question=query, rewritten_query=query,
            intent_status="pending", intent_summary="", entity_candidates=[], confirmed_entities=[],
            item_names=[], clarification_question="")
    else:
        store = getattr(getattr(runtime, "context", None), "history_store", None)
        if state.get("memory_scope") and getattr(store, "memory", None):
            from app.customer_memory.turn import handle
            updates = await handle(state, store.memory, process_dialogue_turn)
        else:
            updates = await process_dialogue_turn(query, state.get("chat_history", []),
                state.get("dialogue_state", {}), state.get("task_id"))
        updates["query_node_trace"] = ["node_item_name_confirm"]
    context = runtime.context if runtime is not None else None
    reason = ""
    if mode == "live" and not updates.get("answer"):
        pending = (state.get("dialogue_state") or {}).get("pending")
        reason = manual_scope(query, pending)
        # 用户明示的禁网约束与模型参数组无关。普通手册偏好仍由参数组控制。
        tuning = current_query_tuning()
        if reason != "local_only" and not getattr(tuning, "retrieval32", False):
            reason = ""
        if (not reason and getattr(context, "allow_web_search", True)
                and getattr(tuning, "manual_first", False)):
            from app.query_process.latency import manual_only, record
            original = query
            if pending and pending.get("pending_type") != "memory" and (
                    recognize_control(query, pending) or {}).get("intent") in ("select", "resume"):
                original = pending["question"]
            if manual_only(original, updates):
                reason = "p33_manual"
                record("web_suppressed")
        if reason:
            logger.info("[node_item_name_confirm] 限定本地证据 | 原因=%s", reason)
    if reason or not getattr(context, "allow_web_search", True):
        # 意图引擎在确认商品后才生成本轮计划，在此收窄方向，保留它算出的所有预算。
        plan = updates.get("retrieval_plan", state.get("retrieval_plan", {}))
        directions = plan.get("enabled_directions", ["question_vector", "hyde_vector", "knowledge_graph"])
        enabled = [direction for direction in directions if direction != "web_search"]
        updates["retrieval_plan"] = {**plan, "enabled_directions": enabled}
        logger.info("[node_item_name_confirm] 本轮禁用 Web 检索 | 剩余方向数=%d", len(enabled))
    store = context.history_store if context is not None else None
    updates["history_user_saved"] = await persist_confirmation_history(state, updates, store)
    logger.info("[node_item_name_confirm] 完成 | 状态=%s | 商品数=%d | 候选数=%d | 历史已同步=%s",
                updates["intent_status"], len(updates.get("item_names", [])), len(updates.get("entity_candidates", [])), updates["history_user_saved"])
    return updates
