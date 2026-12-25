"""评估 Step 3，在查询主图中逐题生成答案，保留用于最终生成的原文。"""
import asyncio
from contextlib import suppress
from pathlib import Path
import re
import time
import traceback
from typing import TypedDict
from uuid import uuid4

from kb.query_process.context import QueryContext
from kb.query_process.main_graph import build_query_graph
from workflow_logging import logger, log_async_step

_CITATIONS = re.compile(r"\[\d+\]")
_PROGRESS_SECONDS = 15


class PipelineResults(TypedDict):
    answer: list[str]
    contexts: list[list[str]]
    answer_status: list[str]


def strip_citations_for_eval(answer: str) -> str:
    """仅清除数字引用角标，图片字段本就与答案正文分开保存。"""
    return _CITATIONS.sub("", answer).strip()


async def _log_wait(index: int, total: int, started: float) -> None:
    while True:
        await asyncio.sleep(_PROGRESS_SECONDS)
        logger.info("[step_3_run_pipeline] 等待查询主图 | 题号=%d/%d | 耗时=%.2fs",
                    index, total, time.monotonic() - started)


@log_async_step
async def step_3_run_pipeline(questions: list[str], *, local_only: bool = True) -> PipelineResults:
    """逐题使用独立空会话，禁用历史存取，直接保留最终生成使用的证据顺序与预算。"""
    total = len(questions)
    output: PipelineResults = {"answer": [], "contexts": [], "answer_status": []}
    logger.info("[step_3_run_pipeline] 待测题数=%d | 仅本地知识库=%s | 历史=禁用", total, local_only)
    graph = build_query_graph()
    context = QueryContext(history_store=None, emit=None, defer_answer_persistence=True,
                           allow_web_search=not local_only)
    for index, question in enumerate(questions, 1):
        started = time.monotonic()
        turn = uuid4().hex
        state = {"task_id": f"eval_{turn}", "session_id": f"eval_session_{turn}",
                 "original_query": question, "original_question": question, "chat_history": [], "is_stream": False}
        logger.info("[step_3_run_pipeline] 调用查询主图 | 题号=%d/%d", index, total)
        heartbeat = asyncio.create_task(_log_wait(index, total, started))
        try:
            result = await graph.ainvoke(state, context=context)
            answer = strip_citations_for_eval(result["answer"])
            # 这是最终 Prompt 的 documents[].text。未选中的候选和被截掉的尾部不能参与评估。
            texts = [doc["text"] for doc in result["context_chunks"]]
            status = result["answer_status"]
        except Exception as error:
            origin = traceback.extract_tb(error.__traceback__)[-1]
            logger.error("[step_3_run_pipeline] 单题失败 | 题号=%d/%d | 异常类型=%s | 位置=%s:%d:%s",
                         index, total, type(error).__name__, Path(origin.filename).name, origin.lineno, origin.name)
            answer, texts, status = "", [], f"error:{type(error).__name__}"
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        output["answer"].append(answer)
        output["contexts"].append(texts)
        output["answer_status"].append(status)
        logger.info("[step_3_run_pipeline] 进度=%d/%d | 状态=%s | 采纳切片数=%d | 耗时=%.2fs",
                    index, total, status, len(texts), time.monotonic() - started)
    logger.info("[step_3_run_pipeline] 输出=answer,contexts,answer_status | 题数=%d", len(output["answer"]))
    return output
