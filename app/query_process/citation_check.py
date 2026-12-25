"""按生成或直答的真实证据表审计数字角标。仅告警，不篡改已发送的模型正文。"""
import re

from workflow_logging import logger

_MARK = re.compile(r"\[([0-9]+)\]")


def indices(text):
    # 超长数字一律视为异常。避免对不受控的超长数字执行 int 转换。
    return {int(v) if len(v)<=9 else -1 for v in _MARK.findall(text)}


def check_markers(answer, docs, citations, *, direct, streamed):
    count=len(citations) if direct else len(docs)
    invalid={n for n in indices(answer) if not 1<=n<=count}
    if invalid:
        source=set().union(*(indices(d.get("text","")) for d in docs))
        logger.warning("[answer.references] 分支=%s | 流式=%s | 可用=%d | 越界=%d | 原文同号=%d",
                       "direct" if direct else "generated",streamed,count,len(invalid),len(invalid & source))
    return len(invalid)
