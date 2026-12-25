"""本地语义边界：新问题保留原句，型号清单只补类别，不从旧会话借主体。"""

from copy import deepcopy
import re
import unicodedata

from workflow_logging import logger, log_step


# 类别词用于确认用户已经给出清单范围，品牌不维护白名单。
PRODUCT_CATEGORIES = (
    "显示器", "手机", "平板", "笔记本", "电脑", "电视", "投影仪", "打印机", "复印机",
    "空调", "冰箱", "洗衣机", "吸尘器", "扫地机", "净水器", "空气净化器", "电饭煲", "咖啡机",
    "路由器", "交换机", "网关", "摄像头", "相机", "镜头", "耳机", "音箱", "手表", "手环",
    "万用表", "示波器", "电源", "传感器", "变频器", "电机", "控制器", "服务器", "硬盘",
    "显卡", "处理器", "汽车", "电动车", "无人机", "机器人", "仪器", "设备", "工具",
)
_REFERENCE = re.compile(r"^(?:它|他们|它们|这[个台款些种]|那[个台款些种]|该[款台产品设备]|上述|刚才|之前|同款)")


def _plain(text):
    return re.sub(r"[\s，。！？,.!?：:]+", "", unicodedata.normalize("NFKC", text)).casefold()


def _subject(text):
    text = re.sub(r"^(?:(?:你好|您好|请问|请|帮我|我想知道|我想了解|我想问|介绍一下|查一下|换个问题|换个话题))+", "", _plain(text))
    match = re.match(r"(.+?)(?:的)?(?:怎么|如何|支持|能否|是否|有哪些|有什么|有哪|型号|参数|规格|价格|多少钱)", text)
    value = match.group(1).rstrip("的") if match else ""
    if not value or _REFERENCE.match(value) or value in PRODUCT_CATEGORIES or value in {"电池", "电压", "电流", "接口", "屏幕", "功能", "其他", "还有", "还", "那"}:
        return ""
    return value


@log_step
def catalog_scope(query):
    """识别询问型号清单的显式主体和类别；不猜品牌、不选择清单中的具体商品。"""
    text = _plain(query)
    text = re.sub(r"^(?:请问|请介绍|我想知道|查一下|帮我查一下|你好|您好)+", "", text)
    patterns = (
        r"(.+?)(?:的)?(?:最新|在售|现有)?(?:产品)?型号(?:都)?(?:有|是)?(?:哪些|什么)(?:呢|吗)?$",
        r"(.+?)(?:都)?(?:有|包括)(?:哪些|什么)(?:最新|在售)?(?:产品)?型号(?:呢|吗)?$",
        r"(.+?)(?:的)?(?:最新|在售|现有)?(?:产品)?型号(?:列表|清单)(?:是什么)?$",
    )
    subject = next((match.group(1).rstrip("的") for pattern in patterns if (match := re.fullmatch(pattern, text))), "")
    if not subject or _REFERENCE.match(subject) or subject in {"还", "还有", "那", "其他"}:
        return None
    category = next((word for word in PRODUCT_CATEGORIES if word in subject), "")
    logger.info("[catalog_scope] 识别清单=%s | 类别已给出=%s", True, bool(category))
    return {"subject": subject, "category": category}


@log_step
def complete_catalog_question(query, dialogue_state):
    """从原始清单问题补入本轮明确类别；继续使用既有 question 槽位持久化。"""
    pending = dialogue_state.get("pending")
    if not pending or pending["requested_slot"] != "question" or pending["item_names"]:
        return ""
    scope = catalog_scope(pending["question"])
    if not scope or scope["category"]:
        return ""
    category = _plain(query)
    category = re.sub(r"^(?:我问的是|我想问|是|就|查|看)", "", category)
    category = re.sub(r"(?:类别|类|的|呢|吧)$", "", category)
    if category not in PRODUCT_CATEGORIES:
        return ""
    logger.info("[complete_catalog_question] 清单类别补充完成")
    return f"{scope['subject']}的{category}有哪些型号？"


@log_step
def enforce_topic_consistency(query, understood, dialogue_state, *, has_history=False):
    """保护当前显式主体；无法安全使用的改写转澄清，普通代词/补型号仍保留续问。"""
    result = deepcopy(understood)
    completed = complete_catalog_question(query, dialogue_state)
    scope = catalog_scope(completed or query)
    if scope:
        # 型号清单没有用户已选定的型号；绝不能拿历史中的某一款当过滤条件。
        result.update(intent="knowledge_query", operation="continue" if completed else "start",
                      rewritten_query=completed or query.strip(), item_names=[],
                      needs_clarification=not bool(scope["category"]))
        logger.info("[intent.consistency] 分支=型号清单 | 补类别=%s | 需澄清=%s", bool(completed), result["needs_clarification"])
        return result
    if result["intent"] not in {"product_query", "knowledge_query"}:
        return result
    source, rewritten = _plain(query), _plain(result["rewritten_query"])
    subject = _subject(query)
    pending = dialogue_state.get("pending")
    pending_scope = catalog_scope(pending["question"]) if pending and pending["requested_slot"] == "question" else None
    if pending_scope and not pending_scope["category"] and not subject and result["operation"] in {"continue", "resume"}:
        result.update(intent="knowledge_query", rewritten_query=pending["question"],
                      item_names=[], needs_clarification=True)
        logger.info("[intent.consistency] 分支=清单类别仍未补全 | 保留原清单范围")
        return result
    drifting = bool(subject and subject not in rewritten)
    starting = result["operation"] in {"start", "interrupt"}
    contextual = has_history or bool(dialogue_state.get("confirmed_entities") or pending)
    known = list(dialogue_state.get("confirmed_entities") or [])
    if pending:
        known.extend(pending["confirmed_entities"])
    known_names = [_plain(name) for entity in known for name in
                   [entity["name"], entity.get("query_name", ""), *(entity.get("aliases") or [])] if name]
    explicit_new_subject = bool(subject and contextual and not any(
        subject in name or name in subject for name in known_names))
    if (drifting or explicit_new_subject) and not starting:
        result["operation"] = "start"
        if drifting:
            result["needs_clarification"] = True
        starting = True
        logger.warning("[intent.consistency] 分支=显式主体边界 | 改写漂移=%s | 已隔离旧范围", drifting)
    if starting:
        # start 的问题已经独立，无须让模型把历史内容再次写进原句。
        result["rewritten_query"] = query.strip()
        if contextual:
            grounded = [name for name in result["item_names"] if _plain(name) in source]
            removed = len(result["item_names"]) - len(grounded)
            result["item_names"] = grounded
            if removed:
                result["needs_clarification"] = True
                logger.warning("[intent.consistency] 分支=新主题商品未获原句支持 | 已移除数=%d", removed)
        logger.info("[intent.consistency] 分支=保留当前原句 | 原改写改变=%s | 商品数=%d", source != rewritten, len(result["item_names"]))
    return result
