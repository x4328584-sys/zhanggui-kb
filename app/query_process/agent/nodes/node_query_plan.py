"""一次结构生成。已确认的两款对比商品在回退时继续分开检索。"""

import asyncio
import json
import re
from pathlib import Path
import time
import traceback

from app.lm.answer_utils import generate_answer
from app.query_process.tuning import current_query_tuning
from app.query_process.agent.prompts.query_plan import build_query_plan_messages
from app.query_process.query_planning import (
    load_query_plan_config, needs_query_plan, single_query_plan, validate_query_plan,
    is_scoped_comparison, pair_fallback, split_covers_pair,
    is_open_replacement, replacement_fallback, shared_series,
)
from state import WorkflowState
from workflow_logging import logger, log_async_step

NODE_NAME = "node_query_plan"

_COMPARISON_END = re.compile(
    r"(?:有(?:什么|哪些|何)(?:区别|差异|不同(?:之处)?)|是否(?:一不)?一样|一不一样|一样吗|差多少)"
    r"[呢啊吗？?。！!\s]*$"
)


def series_topic(query, parts):
    """两型号之间只有连接词时去掉连接词，保留两侧条件及非空操作主题。"""
    first, second = parts
    head = query[:first.start()].strip()
    middle = query[first.end():second.start()].strip()
    tail = query[second.end():].strip()
    if re.fullmatch(r"(?:和|跟|与|及|以及|、|相比|对比|比较|比)", middle):
        middle = ""
    if re.fullmatch(r"(?:请|帮我|请帮我)?(?:对比|比较)(?:一下)?", head):
        head = ""
    tail = re.sub(r"^(?:相比|分别|各自)?[，,：:\s]*(?:分别|各自)?(?:的)?", "", tail)
    focus = _COMPARISON_END.sub("", tail).strip(" ，,。？?")
    # 无明确维度时仍保留泛比较问题，不能用一句背景代替用户的查询。
    return " ".join(x for x in (head, middle, focus or tail) if x)[:1200] or "规格"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("查询计划 JSON 包含重复字段")
        result[key] = value
    return result


@log_async_step
async def node_query_plan(state: WorkflowState) -> dict:
    """返回独立 query_plan 和空执行结果；不写历史、答案，也不修改输入状态。"""
    started = time.monotonic()
    plan = single_query_plan(state)
    warnings = list(state.get("retrieval_warnings", []))
    stage = "gate"
    scope=state.get("item_names") or []
    query=state.get("original_query") or ""
    enabled=needs_query_plan(state)
    parts=shared_series(state) if enabled else []
    if parts:
        if getattr(current_query_tuning(), "refine_scope", False):
            topic = series_topic(query, parts)
            logger.info("[%s] 同册主题提取 | 主题字符数=%d", NODE_NAME, len(topic))
        else:
            topic=query[:parts[0].start()]+" "+query[parts[0].end():parts[1].start()]+" "+query[parts[1].end():]
            topic=topic.strip(" 与和跟、对比").strip()[:1200] or "规格"
        for fact in state.get("memory_context",[]):
            if fact.get("text"):
                topic=topic.replace(fact["text"]," ").strip() or "规格"
        plan=validate_query_plan(dict(mode="parallel",subqueries=[
            dict(id=f"q{i}",query=f"{part[0]} {topic}",item_names=list(scope),depends_on=[],
                 use_hyde=False,use_web=False) for i,part in enumerate(parts,1)]),state)
        logger.info("[%s] 同册子型号独立检索 | 子查询数=2", NODE_NAME)
    elif enabled:
        paired = is_scoped_comparison(state)
        replace = is_open_replacement(state)
        try:
            stage = "config"
            config = load_query_plan_config()
            messages = build_query_plan_messages(state)
            stage = "generate"
            logger.info("[%s] 阶段=生成规划 | 结构尝试=1/1 | 时限=%.1fs", NODE_NAME, config.timeout)
            async with asyncio.timeout(config.timeout):
                raw = await generate_answer(messages, is_stream=False, config=config)
            stage = "validate"
            plan = validate_query_plan(json.loads(raw, object_pairs_hook=_unique_object), state)
            if paired and not split_covers_pair(plan,state["item_names"]):
                stage = "split"
                raise ValueError("两款商品未分开规划")
            if replace and not any(not s["item_names"] for s in plan["subqueries"]):
                stage = "catalog"
                raise ValueError("换购计划遗漏选购范围")
        except Exception as error:
            positions = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                                    for frame in traceback.extract_tb(error.__traceback__))
            if paired:
                plan = pair_fallback(state)
            elif replace:
                plan = replacement_fallback(state)
            logger.warning("[%s] 规划失败并降级%s | 阶段=%s | 异常类型=%s | 位置=%s",
                           NODE_NAME, "双商品并行" if paired else ("换购并行" if replace else "单查询"),
                           stage,type(error).__name__,positions)
            if "QUERY_PLAN_FALLBACK" not in warnings:
                warnings.append("QUERY_PLAN_FALLBACK")
    logger.info("[%s] 模式=%s | 子查询数=%d | 输出=query_plan | 耗时=%.2fs",
                NODE_NAME, plan["mode"], len(plan["subqueries"]), time.monotonic() - started)
    return {"query_plan": plan, "subquery_results": {}, "evidence_coverage": {}, "query_round": 0,
            "retrieval_warnings": warnings, "query_node_trace": [NODE_NAME]}


__all__ = ["node_query_plan"]
