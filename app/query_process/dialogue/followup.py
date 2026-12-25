"""P32 的序号与短指代，只用当前会话最新有效推荐或已核实的查询范围。"""
import asyncio
import hashlib
import re

from app.query_process.comparison import PAIR
from app.query_process.query_planning import _model_identifiers
from workflow_logging import logger
from . import subjects
from .manual_models import _BRAND, _TECH

LABEL = "指代商品"
_NUM = "一二三四五六七八九十"
_ORDER = re.compile(r"第\s*([0-9]{1,4}|[一二三四五六七八九十])\s*(?:款|台|个(?:型号|产品|设备))")
_THIS = re.compile(r"^(?:请问|那么?|再问一下|请问一下|我想问一下)?[，,\s]*"
                   r"(?P<subject>它(?!们)|这款|这台|该型号|该机)(?=的|还|能|支持|是否|有|可以|怎么|如何|需要|可否|是|用|无线|[，,\s])")


def trace(task, branch, slot, count=0, round_=0):
    """业务分支必须是内部常量。非标准任务 ID 使用短摘要，避免透传自由文本。"""
    key = task if re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", task) else hashlib.sha256(task.encode()).hexdigest()[:16]
    logger.info("[dialogue32.clarify] task=%s branch=%s slot=%s candidates=%d round=%d",
                key, branch, slot, count, round_)


def waiting(pending):
    return bool(pending and pending.get("item_names") == [LABEL] and pending.get("candidates"))


def applies(query, pending):
    """有明确新型号、设备否定或购买意图时不把问题改写成最近的商品。"""
    if not (_ORDER.search(query) or _THIS.match(query)):
        return False
    if (pending and not waiting(pending)) or _model_identifiers(_TECH.sub(" ", query)) or _BRAND.search(query):
        return False
    if re.search("推荐|退货|不是第|不要第|排除|除了|已卖|买过|在用|我的|我家|忘记|删除|更正", query):
        return False
    return not subjects.device_categories(query)


def _index(match):
    token = match[1]
    return int(token)-1 if token.isdigit() else _NUM.index(token)


def rewrite(query, names):
    if _ORDER.search(query):
        seq = iter(names)
        return _ORDER.sub(lambda _: next(seq), query)
    return _THIS.sub(lambda _: names[0], query, count=1)


def ordered_pair(original, rewritten, names):
    """只有两个不同有效序号、且替换结果与已核实的改写完全一致时才返回对应关系。"""
    matches = list(_ORDER.finditer(original))
    if (len(names) != 2 or names[0] == names[1] or len(matches) != 2
            or len({_index(m) for m in matches}) != 2
            or any(not 0 <= _index(m) < 3 for m in matches)
            or rewrite(original, names) != rewritten):
        return []
    return [(m[0], name) for m, name in zip(matches, names, strict=True)]


def display_order(query, rows):
    """检索服从提问次序。下一轮的选择列表保持原序。"""
    orders = [_index(m) for m in _ORDER.finditer(query)]
    return [row for _, row in sorted(zip(orders, rows))] if len(orders) == len(rows) else rows


async def resolve(query, history, snapshot, *, selected=None):
    """返回分支、待查询问题与已核实主体。多个候选始终维持原推荐顺序。"""
    pending = snapshot["pending"]
    if waiting(pending):
        previous = [r["name"] for r in pending["candidates"]]
    elif snapshot["last_intent"] == "product_query":
        previous = [r["name"] for r in snapshot["confirmed_entities"]]
    elif (not snapshot["last_intent"] and snapshot["last_task_id"] and history
          and history[-1].get("role") == "assistant"):
        previous = history[-1].get("item_names", [])
    else:
        previous = []
    question = pending["question"] if selected is not None else query
    if (not isinstance(previous, list) or not 1 <= len(previous) <= 3
            or any(not isinstance(n, str) or not 0 < len(n) <= 128 for n in previous)
            or len(set(previous)) != len(previous)):
        return "reference_missing", question, []
    orders = [_index(m) for m in _ORDER.finditer(query)]
    if selected is not None:
        orders = [selected]
    if (len(orders) > 2 or len(set(orders)) != len(orders)
            or any(not 0 <= i < len(previous) for i in orders)):
        return "ordinal_invalid", question, []
    if len(orders) == 1 and PAIR.search(question):
        return "comparison_incomplete", question, []
    try:
        rows = await asyncio.to_thread(subjects.verify_history_names, previous)
    except Exception as exc:
        logger.warning("[dialogue32.verify] 精确复核不可用 | 类型=%s",type(exc).__name__)
        return "reference_unavailable", question, []
    if [r["name"] for r in rows] != previous or len({r["entity_id"] for r in rows}) != len(previous):
        return "reference_stale", question, []
    if not orders and len(rows)>1:
        return "pronoun_ambiguous", question, rows
    chosen = [rows[i] for i in orders] if orders else rows
    mapped = rewrite(question, [r["name"] for r in chosen])
    if len(mapped)>4000:
        return "reference_too_long", question, []
    return "reference_resolved", mapped, chosen
