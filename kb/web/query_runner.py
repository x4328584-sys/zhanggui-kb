"""将真实查询主图生命周期转换为前端事件，不泄露共享状态或内部模型输出。"""

import asyncio
from copy import deepcopy

from kb.query_process.main_graph import build_query_graph
from kb.query_process.context import QueryContext
from kb.web.answer_payload import normalize_image_urls
from kb.web.dialogue_payload import normalize_dialogue_summary
from state import WorkflowState
from workflow_logging import logger, log_async_step, log_step


NODE_LABELS = {
    "node_item_name_confirm": "理解问题与确认主体",
    "node_query_plan": "拆分查询目标",
    "node_execute_query_plan": "检索子问题",
    "node_search_embedding": "知识库向量检索",
    "node_search_embedding_hyde": "HyDE扩展检索",
    "node_query_kg": "知识图谱查询",
    "node_web_search_mcp": "联网搜索",
    "node_rrf": "融合检索结果",
    "node_rerank": "相关性重排",
    "node_answer_output": "整理回答",
}
BASE_NODES = set(NODE_LABELS) - {"node_query_plan", "node_execute_query_plan"}


def normalize_subquery_progress(data: dict) -> dict:
    """仅转发有界子任务进度字段，正文与查询计划不进入SSE进度。"""
    if (data.get("node") != "node_execute_query_plan" or data.get("subquery_id") not in {"q1", "q2", "q3"}
            or data.get("step_id") != data.get("subquery_id")
            or data.get("stage") not in {"retrieval", "dependency", "complete"}
            or data.get("status") not in {"running", "completed", "failed", "blocked"}):
        raise ValueError("子查询进度格式无效")
    for key, lower, upper in (("total_subqueries", 1, 3), ("completed_subqueries", 0, 3), ("round", 1, 2)):
        if type(data.get(key)) is not int or not lower <= data[key] <= upper:
            raise ValueError("子查询进度计数无效")
    if data["completed_subqueries"] > data["total_subqueries"]:
        raise ValueError("子查询完成计数超出总数")
    return {key: data[key] for key in ("node", "step_id", "subquery_id", "stage", "status",
                                     "total_subqueries", "completed_subqueries", "round")}


def extract_delta_text(chunk) -> str:
    """只取模型的可见文本块，忽略工具调用和思考块。"""
    content = getattr(chunk, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part["text"] for part in content
                       if isinstance(part, dict) and part.get("type") in {"text", "text_delta"}
                       and isinstance(part.get("text"), str))
    return ""


@log_step
def build_query_final(state: WorkflowState) -> dict:
    """只返回答案与引用的白名单字段，骨架提示与业务答案分开。"""
    answer = state.get("answer", "")
    if not isinstance(answer, str) or len(answer) > 200_000:
        raise ValueError("查询答案格式或长度无效")
    answer_status = state.get("answer_status")
    if answer_status == "needs_clarification":
        status = "needs_clarification"
    elif answer_status in {"failed", "insufficient_evidence"}:
        status = "failed" if answer_status == "failed" else "completed"
    elif answer_status == "stub" or state.get("retrieval_status") == "stub_complete":
        status = "stub"
    elif answer_status == "generated":
        status = "completed"
    else:
        raise ValueError("查询主图未返回有效结束状态")
    citations = []
    for source in state.get("answer_citations", [])[:50]:
        if not isinstance(source, dict):
            continue
        citation = {key: source[key] for key in ("evidence_id", "file_title", "source_type", "source_url")
                    if isinstance(source.get(key), str)}
        if {"evidence_id", "file_title", "source_type"} <= citation.keys():
            citations.append(citation)
    names = state.get("item_names")
    if not isinstance(names, list):
        names = [entity["name"] for entity in state.get("confirmed_entities", [])
                 if isinstance(entity, dict) and isinstance(entity.get("name"), str)]
    item_names = list(dict.fromkeys(name for name in names if isinstance(name, str) and name.strip()))[:50]
    rewritten = state.get("rewritten_query", state.get("rewritten_question", ""))
    images = normalize_image_urls(state.get("image_urls", []))
    result = {"answer": answer, "citations": citations, "image_urls": images, "images": deepcopy(images),
              "status": status, "mode": "stub" if status == "stub" else "live",
              "history_assistant_saved": state.get("history_assistant_saved") is True,
              "_history": {"rewritten_query": rewritten if isinstance(rewritten, str) else "",
                           "item_names": item_names}}
    if "dialogue_state" in state and status in {"completed", "needs_clarification"}:
        from app.query_process.dialogue.state import validate_dialogue_state
        result["_history"]["dialogue_state"] = validate_dialogue_state(state["dialogue_state"])
    if state.get("memory_scope") and status in {"completed", "needs_clarification"}:
        facts = state.get("memory_context", [])
        result["_history"]["memory"] = {
            "scope": state["memory_scope"], "refs": [m["id"] for m in facts],
            "control": bool(state.get("memory_control")), "extract": bool(state.get("memory_extract"))}
        result["memory_refs"] = [{"marker":m["marker"], "category":m["category"], "text":m["text"],
                                  "cited":"[" + m["marker"] + "]" in answer} for m in facts]
    if "dialogue_summary" in state:
        result["dialogue_summary"] = normalize_dialogue_summary(state["dialogue_summary"])
    if status == "stub":
        result["message"] = "查询流程已跑通，当前为流程验证模式，未执行真实检索及答案生成。"
    logger.info("[build_query_final] 状态=%s | 引用数=%d | 图片数=%d", status, len(citations), len(images))
    return result


@log_async_step
async def run_query_graph(state: WorkflowState, emit, *, stream: bool = True, history_store=None) -> dict:
    """消费真实主图事件；仅答案输出节点的可见增量进入 delta。"""
    graph = build_query_graph()
    started, completed = set(), set()
    total = len(BASE_NODES)
    final_state = None
    copied_state = deepcopy(state)
    copied_state["is_stream"] = stream
    delta_texts = {"direct": "", "legacy": ""}
    delivered_text = ""
    delta_lock = asyncio.Lock()

    async def forward_delta(source: str, text: str) -> None:
        """两种传输保留各自前缀，重复内容只交付一次，不合并互相冲突的流。"""
        nonlocal delivered_text
        if not stream or not isinstance(text, str) or not text:
            return
        async with delta_lock:
            delta_texts[source] += text
            candidate = delta_texts[source]
            if candidate.startswith(delivered_text):
                suffix = candidate[len(delivered_text):]
                if suffix:
                    await emit("delta", {"text": suffix})
                    delivered_text = candidate
            elif not delivered_text.startswith(candidate):
                logger.warning("[run_query_graph] 答案增量来源不一致 | 来源=%s | 保留已交付流", source)

    async def node_emit(event: str, data: dict) -> None:
        """节点只交付增量；最终聚合与存档交由服务层，防止提前发布终态。"""
        if event == "delta" and isinstance(data, dict):
            await forward_delta("direct", data.get("text", ""))
        elif event == "progress" and isinstance(data, dict):
            detail = normalize_subquery_progress(data)
            await emit("progress", {**detail, "label": "检索子问题",
                "total": total, "completed": len(completed),
                "percent": min(99, round((len(completed) + detail["completed_subqueries"] / detail["total_subqueries"]) * 100 / total)),
                "done_list": [key for key in NODE_LABELS if key in completed],
                "running_list": [key for key in NODE_LABELS if key in started - completed]})
        elif event == "final":
            logger.debug("[run_query_graph] 延后节点终态 | 等待图聚合与服务存档")

    async def progress(node: str, status: str) -> None:
        await emit("progress", {
            "node": node, "label": NODE_LABELS[node], "status": status,
            "completed": len(completed), "total": total,
            "percent": min(100, round(len(completed) * 100 / total)),
            "done_list": [name for name in NODE_LABELS if name in completed],
            "running_list": [name for name in NODE_LABELS if name in started - completed],
        })

    async for event in graph.astream_events(
        copied_state, config={"run_name": "query_workflow"}, version="v2",
        context=QueryContext(history_store=history_store, emit=node_emit, defer_answer_persistence=True)
    ):
        kind, name = event["event"], event["name"]
        metadata = event.get("metadata", {})
        node = metadata.get("langgraph_node")
        if name in NODE_LABELS and node == name:
            if kind == "on_chain_start" and name not in started:
                if name == "node_query_plan":
                    total = 4
                started.add(name)
                await progress(name, "running")
                logger.info("[run_query_graph] 节点进入 | 节点=%s", name)
            elif kind == "on_chain_end" and name not in completed:
                completed.add(name)
                output = event.get("data", {}).get("output", {})
                shortcut = name == "node_item_name_confirm" and isinstance(output, dict) and (
                    output.get("intent_status") == "needs_clarification"
                    or bool(output.get("answer")) or bool(state.get("answer")))
                if shortcut:
                    total = 2
                elif name == "node_query_plan" and isinstance(output, dict) and output.get("query_plan", {}).get("mode") == "single":
                    total = 9
                await progress(name, "done")
                logger.info("[run_query_graph] 节点完成 | 节点=%s | 进度=%d/%d", name, len(completed), total)
                if shortcut:
                    for skipped in BASE_NODES - {"node_item_name_confirm", "node_answer_output"}:
                        await progress(skipped, "skipped")
        if (kind == "on_chain_end" and name == "query_workflow"
                and not event.get("parent_ids")):
            final_state = event.get("data", {}).get("output")
        if stream and node == "node_answer_output":
            text = ""
            if kind == "on_chat_model_stream":
                text = extract_delta_text(event.get("data", {}).get("chunk"))
            elif kind == "on_custom_event" and name == "answer_delta":
                text = event.get("data", {}).get("text", "")
            if isinstance(text, str) and text:
                await forward_delta("legacy", text)
    if not isinstance(final_state, dict):
        raise ValueError("查询主图没有产生最终状态")
    result = build_query_final(final_state)
    result["done_list"] = [name for name in NODE_LABELS if name in completed]
    result["running_list"] = []
    return result
