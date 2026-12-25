"""局部证据约束。只检查用户明示的单一型号或明确要求的量纲。"""
import re
import unicodedata

from app.query_process.query_planning import _model_identifiers
from workflow_logging import logger


def _norm(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _single_model(query, items):
    if items or re.search(r"对比|比较|哪款|两款|两台|分别|区别|相比|兼容|以及|[与和、/]", query):
        return None
    tokens = _model_identifiers(query)
    if len(tokens) != 1:
        return None
    token = next(iter(tokens))
    if len(token) < 4 or sum(c.isdigit() for c in token) < 2:
        return None
    return token


# 问句必须明示计量单位。证据可以使用同一量纲的其他常见单位。
_FAMILIES = {
    "天数或年月": r"个月|季度|星期|年|月|周|天|日|years?|months?|weeks?|days?",
    "时分秒": r"小时|分钟|秒钟|毫秒|秒|hours?|minutes?|seconds?|ms|hrs?|min|s|h",
    "长度": r"英寸|毫米|厘米|公分|千米|米|寸|mm|cm|km|inches|inch|in|m",
    "质量": r"千克|公斤|毫克|克|斤|kg|mg|g",
    "功率": r"千瓦|毫瓦|瓦特|瓦|kw|mw|watts?|w",
    "频率": r"吉赫兹|兆赫兹|千赫兹|赫兹|赫|[gmk]?hz",
    "亮度": r"尼特|坎德拉每平方米|nits?|cd\s*(?:/|·)?\s*m\s*[-−]?2",
    "容量": r"千字节|兆字节|吉字节|太字节|字节|[kmgt]i?b",
    "电压": r"毫伏|伏特|伏|mv|volts?|v",
    "电流": r"毫安|安培|安|ma|amps?|a",
    "噪声": r"分贝|db(?:\(a\))?",
}
_VALUE = r"(?:\d+(?:\.\d+)?|[零一二三四五六七八九十百千万两半]+)"
_ASK = re.compile(r"(?:多少|几)\s*(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _FAMILIES.items())
                  + r")(?![a-z])(?=$|[?？。!！,，\s的呢吗呀啊左右以内以上以下])")
_SUPPORT = {
    family: re.compile(r"(?:(?<![a-z0-9])" + _VALUE + r"\s*(?:" + unit + r")(?![a-z0-9])|"
                       r"(?<![a-z0-9])(?:" + unit + r")[\s:|()]+" + _VALUE + r"(?![a-z0-9]))")
    for family, unit in _FAMILIES.items()
}


def requested_dimension(query):
    """多目标、比较和非数值问题保持原路径。"""
    text = _norm(query).strip().rstrip("。?！! ")
    if re.search(r"分别|各自|和|与|以及|或者|对比|比较|区别|还是|如何|怎么|为何|为什么|能否|是否|[?;、]", text):
        return None
    matches = list(_ASK.finditer(text))
    if len(matches) != 1 or len(re.findall(r"多少|几", text)) != 1:
        return None
    if re.search(r"[,，。！!]", text[matches[0].end():]):
        return None
    return matches[0].lastgroup


def supports_quantity(text, dimension):
    if dimension == "质量":
        text = re.sub(r"(?<!\d)[2345]G(?=网络|信号|通信|移动|模块|制式)", "", text)
    return bool(_SUPPORT[dimension].search(_norm(text)))


def constrain_local(rows, query, item_names, tuning):
    """打分后、截断前约束本地候选。只返回原行的子集，不改变分值、顺序及文档。"""
    if not rows or not query or not tuning or not (tuning.match_model or tuning.check_units):
        return rows
    token = _single_model(query, item_names) if tuning.match_model else None
    if token:
        matched = {r["doc"]["item_name"] for r in rows
                   if isinstance(r["doc"].get("item_name"), str)
                   and token in _model_identifiers(r["doc"]["item_name"])}
        if len(matched) == 1:
            before = len(rows)
            rows = [r for r in rows if r["doc"].get("item_name") in matched]
            logger.info("[constrain_local] 唯一显式型号 | 输入=%d | 输出=%d", before, len(rows))
    dimension = requested_dimension(query) if tuning.check_units else None
    if dimension:
        before = len(rows)
        rows = [r for r in rows if supports_quantity(r["doc"].get("text", ""), dimension)]
        logger.info("[constrain_local] 数值单位核验 | 量纲=%s | 输入=%d | 输出=%d",
                    dimension, before, len(rows))
    return rows
