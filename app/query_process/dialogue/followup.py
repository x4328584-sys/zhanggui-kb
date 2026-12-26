"""P32 的序号与短指代，只用当前会话最新有效推荐或已核实的查询范围。"""
import asyncio
import hashlib
import re

from app.query_process.comparison import PAIR
from app.query_process.query_planning import _model_identifiers
from workflow_logging import logger
from . import subjects
from .consistency import PRODUCT_CATEGORIES
from .manual_models import _BRAND, _TECH

LABEL = "指代商品"
_NUM = "一二三四五六七八九十"
_ORDER = re.compile(r"第\s*([0-9]{1,4}|[一二三四五六七八九十])\s*(?:款|台|个(?:型号|产品|设备))")
_KIND = "|".join(map(re.escape, sorted(PRODUCT_CATEGORIES, key=len, reverse=True)))
_THIS = re.compile(
    r"^(?:请问一下|请问|那么?|再问一下|我想问一下|继续问?(?:上面|刚才|前面)的?)?[，,\s]*"
    rf"(?P<subject>它(?!们)|(?:这款|这台|该)(?P<kind>{_KIND})|这款|这台|该型号|该机)"
    r"(?=的|还|能|支持|是否|有|可以|怎么|如何|需要|可否|是|用|无线|显示|出现|没有|无信号|[，,\s])")
_ELLIPSIS = re.compile(r"^那么?[，,\s]*(?=(?:如果)?(?:还是|一直)?(?:没有信号|无信号|黑屏|无法开机|开不了机)"
                       r"(?:了|时)?[，,\s]*(?:怎么|如何)|(?:怎么|如何)(?:安装|连接|设置|重启))")
_SWITCH = re.compile(rf"^换(?:成)?(?:另)?一?(?:台|款)(?:{_KIND})?(?:呢|怎么查)?[？?]?$")
# 仅识别独立的资料范围指令。保留“不要联网的设备”等商品限定语。
_LOCAL = re.compile(
    r"(?:^|[，,。；;！？!?])\s*请?(?:(?:不要|别|禁止)(?:再)?(?:联网|上网)(?:查一下|查|搜索|检索)?"
    r"|(?:只|仅)(?:查|看|按|参考|用|限)(?:本地)?(?:手册|说明书|知识库|本地)(?:回答)?)"
    r"\s*(?=$|[，,。；;！？!?])")
_WEB_TRAILER = re.compile(
    r"[？?，,。.；;！!]\s*请?(?:再)?(?:联网|上网)(?:查|搜索|检索)(?:一下)?[。.!！?？\s]*$")


def subject_text(query):
    """仅供主体判断使用。原问题仍交给检索范围判断和待确认快照。"""
    text, removed = _LOCAL.subn("", query.strip())
    return text.strip("，,。；;！？!? \t\n") if removed else text


def trace(task, branch, slot, count=0, round_=0):
    """业务分支必须是内部常量。非标准任务 ID 使用短摘要，避免透传自由文本。"""
    key = task if re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", task) else hashlib.sha256(task.encode()).hexdigest()[:16]
    logger.info("[dialogue32.clarify] task=%s branch=%s slot=%s candidates=%d round=%d",
                key, branch, slot, count, round_)


def waiting(pending):
    return bool(pending and pending.get("item_names") == [LABEL] and pending.get("candidates"))


def applies(query, pending):
    """明确换机只追问。新型号、设备否定或购买意图不沿用上轮商品。"""
    text = subject_text(query)
    if _SWITCH.fullmatch(text) or (not text and _LOCAL.search(query.strip())):
        return not pending
    ref = _THIS.match(text)
    if not (ref or _ORDER.search(text) or _ELLIPSIS.match(text)):
        return False
    if (pending and not waiting(pending)) or _model_identifiers(_TECH.sub(" ", query)) or _BRAND.search(query):
        return False
    if re.search(r"推荐|退货|不是第|不要第|排除|除了|已卖|购买|买过|在用|我的|我家|忘记|删除|更正|另一|另外一|换成|换款|换台", text):
        return False
    # 只接受指代紧跟的品类，以及连接动作末尾的对象。其他设备名仍需走主体确认。
    rest = text[ref.end():] if ref else text
    if ref:
        rest = re.sub(r"(?:连接|连到|接上|外接)(?:到)?(?:电脑|笔记本|手机)(?:吗|呢)?[？?]?$", "", rest)
    return not subjects.device_categories(rest)


def _index(match):
    token = match[1]
    return int(token)-1 if token.isdigit() else _NUM.index(token)


def rewrite(query, names):
    if _ORDER.search(query):
        seq = iter(names)
        return _ORDER.sub(lambda _: next(seq), query)
    text = subject_text(query)
    if _ELLIPSIS.match(text):
        return _ELLIPSIS.sub(lambda _: names[0], text, count=1)
    return _THIS.sub(lambda _: names[0], text, count=1)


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


def _previous_question(history, name, task):
    """只改资料范围时，仅复用紧邻、已过滤、可与唯一商品核对的用户问题。"""
    if not task or len(history) < 2:
        return ""
    user, answer = history[-2:]
    if any(not isinstance(row, dict) or row.get("query_id", task) != task for row in (user, answer)):
        return ""
    if user.get("role") != "user" or answer.get("role") != "assistant":
        return ""
    previous = user.get("content")
    if not isinstance(previous, str) or not 0 < len(previous) <= 4000:
        return ""
    # 不带入旧回答或旧问题后附加的联网要求。
    question = _WEB_TRAILER.sub("", subject_text(previous)).rstrip("？?。.!！ \t\n")
    # 多问、未能分离的网页要求不可截取后重放。
    if re.search(r"[？?。；;！!\n]|(?:联网|上网|网上|官网|网页|全网)(?:再)?(?:查|搜|检索|核实)", question):
        return ""
    if not question or PAIR.search(question) or _ORDER.search(question):
        return ""
    if question.startswith(name):
        question = "它" + question[len(name):].strip()
    if not applies(question, None) or not (_THIS.match(question) or _ELLIPSIS.match(question)):
        return ""
    return question


async def resolve(query, history, snapshot, *, selected=None):
    """返回分支、待查询问题与已核实主体。多个候选始终维持原推荐顺序。"""
    if _SWITCH.fullmatch(subject_text(query)):
        return "device_switch", query, []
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
    if not subject_text(question):
        repeat = (_previous_question(history, previous[0], snapshot["last_task_id"])
                  if snapshot["last_intent"] == "product_query" and len(previous) == 1 else "")
        if not repeat:
            return "reference_question_missing", question, []
        question = repeat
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
    chosen = [rows[i] for i in orders] if orders else rows
    ref = _THIS.match(subject_text(question))
    if ref and ref["kind"] and any(ref["kind"] not in subjects.catalog_kinds(row["name"]) for row in chosen):
        return "reference_kind_mismatch", question, []
    if not orders and len(rows)>1:
        return "pronoun_ambiguous", question, rows
    mapped = rewrite(question, [r["name"] for r in chosen])
    if len(mapped)>4000:
        return "reference_too_long", question, []
    return "reference_resolved", mapped, chosen
