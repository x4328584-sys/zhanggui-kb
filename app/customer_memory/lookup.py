"""只对明确的客户信息问题读取账本；商品能力问题必须走商品证据链。"""
import re

from app.query_process.dialogue.subjects import catalog_kinds
from app.query_process.tuning import current_query_tuning
from .facts import BUDGET

_PRODUCT = r"打印机|一体机|笔记本|电脑|显示器|路由器|网关|平板|手机|空调|冰箱|洗衣机|电视"
_ROOM = r"客厅|主卧|次卧|厨房|书房|办公室|办公区"
_PLACE = r"办公室|办公区|公司|团队|部门|工作室"
_PREFIX = re.compile(r"^(?:你还记得|你记得|还记得|请问|你知道)?(?:我(?:们)?(?:家里|家|之前|以前|现在|目前|上次)?的?)?")


def select(question, facts):
    """None 表示交回商品流程，空列表表示需要明确告知没有匹配记忆。"""
    if not re.search("我|记得|之前|上次|预算|办公室|团队|公司|部门|工作室",question):
        return None
    q = _PREFIX.sub("", re.sub(r"\s+", "", question)).rstrip("吗呢？?")
    dialogue32 = getattr(current_query_tuning(), "dialogue32", False)
    if dialogue32:
        q = re.sub(r"(多少|几)个人$", r"\1人", q)
        q = re.sub(r"^(?P<place>"+_PLACE+r")?(?:每个月|一个月)", r"\g<place>每月", q)
    kind, category, pattern = "", "", ""
    if m := re.fullmatch(rf"({_ROOM})(?:的)?(?:面积)?(?:是|有)?(?:多少|多大)(?:平|平米|平方米)?", q):
        category, pattern = "usage_env", m[1]+r".{0,14}(?:平|㎡|m2)"
    elif re.fullmatch(rf"(?:(?:{_PLACE})(?:里|的)?(?:有|是|共有|一共|规模是)?)?(?:多少人|几个人|几人|多少个工位|多少名员工)", q):
        category, pattern = "usage_env", r"(?:\d+|[一二三四五六七八九十百]+)\s*(?:人|个工位|名员工|位同事)"
        if dialogue32:
            pattern = r"(?:\d+|[一二两三四五六七八九十百]+)\s*(?:个?人|个工位|名员工|位同事)"
    elif m := re.fullmatch(rf"(?:{_PLACE})?(每天|每日|每月|每周|日均|月均|日|月)(?:的)?(?:打印|打印量|印量)(?:是|有|大约)?多少(?:张|页)?",q):
        category, pattern = "usage_env", {"每周":"每周","每月":"月","月均":"月","月":"月"}.get(m[1],"天|日")
        pattern = rf"(?=.*(?:{pattern}))(?=.*(?:打印|印量))"
        if dialogue32 and "月" in m[1]:
            pattern = r"(?=.*月)(?=.*(?:打印|印量|月印|月均印))"
    elif re.fullmatch(r"(?:办公|使用)环境(?:是|有)?(?:什么|怎样|怎么样|哪些|什么样的)", q):
        category = "usage_env"
    elif m := re.fullmatch(rf"(?:买过|买了|用的|在用|使用|正在用|用)(?:的)?(?:是)?(?:哪|什么)(?:一)?(?:款|台|个|型号|品牌)?(?:的)?({_PRODUCT})?", q):
        category, kind = "owned_item", m[1]
    elif m := re.fullmatch(rf"(?:(?:在用|买过|买|使用)的)?({_PRODUCT})(?:的)?(?:型号)?(?:是|叫)(?:什么|哪一?款|哪一?台)(?:型号)?", q):
        category, kind = "owned_item", m[1]
    elif m := re.fullmatch(rf"(?:买|选购|购买)?({_PRODUCT})?的?(?:采购)?预算(?:上限)?(?:是|有|为)?(?:多少|什么)(?:钱|元)?", q):
        category, kind, pattern = "buying_pref", m[1], BUDGET.pattern
    elif m := re.fullmatch(rf"(?:对|选|买|选购|购买)?({_PRODUCT})?(?:的)?(?:有(?:什么|哪些)(?:要求|偏好|需求)|(?:购买|选购)?(?:偏好|需求|要求)(?:是|有)?(?:什么|哪些|怎样))",q):
        category, kind = "buying_pref", m[1]
    elif m := re.fullmatch(rf"({_PRODUCT})?(?:还有|有|出现过|之前有)(?:什么|哪些)(?:未解决的|没解决的)?(?:故障|报错|售后问题)", q):
        category, kind = "service_note", m[1]
    else:
        return None
    return [m for m in facts if m["category"] == category and (not pattern or re.search(pattern, m["text"]))
            and (not kind or kind in m["text"] or kind in catalog_kinds(m["text"]))]
