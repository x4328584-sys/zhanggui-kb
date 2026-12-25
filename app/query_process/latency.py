"""P33 只在可验证的范围内减少外部请求，疑义交回原流程。"""
import asyncio
import re
import unicodedata

from app.query_process.comparison import PAIR
from app.query_process.dialogue import subjects
from app.query_process.dialogue.catalog_mentions import directory, key, resolve_catalog
from app.query_process.dialogue.consistency import catalog_scope
from app.query_process.dialogue.manual_models import _plain
from app.query_process.manual_metrics import current
from app.query_process.query_planning import _model_identifiers, needs_query_plan
from workflow_logging import logger, log_async_step

# 用户指定外部来源或涉及动态信息时，沿用原有权限与规划。绝不主动添加联网方向。
_EXTERNAL = re.compile(
    r"官网|在线|网上|上网|全网|网站|网页|互联网|联网.{0,5}(?:搜|查|找|核|确认|对照)|"
    r"链接|下载|第三方|外部|实测|测评|评测|新闻|电商|论坛|最新|最近|目前|现在|当[天前]|"
    r"今天|今年|实时|上市|在售|停产|召回|发布|更新|新版|价格|售价|多少钱|报价|购买|库存|"
    r"经销|售后|保修|维修点|政策|驱动包|https?://|web|online|google|百度|搜一下|搜一搜", re.I)
_SERVICE = re.compile(
    r"推荐|值得买|选购|换购|比较一下哪|预算|订单|物流|快递|发票|客服|退换|退款|投诉|"
    r"更正|删除记忆|记住|忘记|验证码|密钥|口令|密码|不是这|不是我|同上|和上|刚才|另一[个台款]|前面|之前|上次")
_TECH = re.compile(
    r"怎么|如何|操作|使用|打开|启用|设置|配置|安装|启动|开机|连接|插[头口]|网口|无线|接口|"
    r"按[键钮]|快捷键|指示灯|故障|报错|模式|菜单|规格|参数|打印|扫描|截图|标称|电源|"
    r"维护|清洁|拆卸|支持|分辨率|功耗|频率|速率|尺寸|重量|容量|续航|说明书|手册|用户指南|"
    r"热键|激活|触摸|调节|亮度|指纹|指示|常亮|闪烁|震感|振动|手势|重置|恢复|底座|"
    r"刷新率|对比度|功率|电压|温度|响应时间|纸盒|蓝牙|色域|净重|像素|转接|"
    r"\b(?:USB|HDMI|BIOS|UEFI|Wi-?Fi|VGA|DP)\b", re.I)
_QUESTION = re.compile(r"怎么|如何|怎样|哪|什么|多少|几[个次秒分钟页天]|是否|能否|[吗?？]")
_LEAD = re.compile(r"^(?:请问一下|请问|请教一下|请教|帮我查一下|我想知道|关于)?[\s，,：:]*")
_ATTRIBUTE = (
    r"分辨率|刷新率|亮度|对比度|色域|响应时间|可视角度|功耗|额定功率|输入电压|"
    r"工作温度|存储温度|重量|净重|尺寸|外形尺寸|电池容量|续航时间|打印速度|"
    r"打印分辨率|扫描分辨率|纸张规格|纸盒容量|月打印量|双面打印|无线打印|"
    r"重置按钮|复位按钮|指示灯|快捷键|恢复出厂设置|自动休眠|底座安装|"
    r"HDMI|USB(?:-?[AC])?|Wi-?Fi|VGA|蓝牙")
_FOLLOW = re.compile(rf"(?:那|那么|还有)?(?:它的)?({_ATTRIBUTE})(?:呢|是多少|怎么样|是多少呢|支持吗)[？?。]?", re.I)
_SIMPLE = re.compile(
    rf"(?:的|请问|支持|是否支持|怎么|如何|怎么设置|如何设置|怎么开启|有没有|有几个|最大|最高|默认|[，,：:\s])*"
    rf"(?P<term>{_ATTRIBUTE})(?:的?功能)?(?:怎么设置|怎么开启|如何设置|是多少|多少|为多少|是什么|"
    r"有几个|在哪[里儿]?|怎么用|如何用|具体是多少|吗|呢|多大|多高)?[？?。！!\s]*", re.I)
_MULTIPLE = re.compile(r"以及|或者|另外|还有一|另一个|第三|另一|两[款台]|同时|相比|跟它|和它|[与和跟比]上")
# 快速确认会跳过意图解析和改写，只对整段可识别的单项短问开放。
_INSTALL = re.compile(r"(?:的)?(?:底座|支架)?(?:怎么|如何|怎样)安装(?:底座|支架)?[？?。！!\s]*")


def _single_product(name):
    # 合册的唯一目录名仍可能对应多个子型号。
    return not re.search(r"[/／&＆、]|系列|\bseries\b", name, re.I)


def record(label):
    meter = current.get()
    if meter is not None:
        with meter.lock:
            meter.values[label] = meter.values.get(label, 0) + 1
    logger.info("[p33.route] 分支=%s", label)


def _prefix(query, catalog):
    """只认目录中的完整前缀或无冲突、含数字的独立型号，拒绝品牌冲突及未知后缀。"""
    text = _LEAD.sub("", _plain(query))
    aliases, pattern = directory(tuple(sorted(catalog)))
    hit = pattern.match(text) if pattern else None
    if not hit:
        return None
    options = aliases[key(hit[0])]
    if len(options) != 1 or not _model_identifiers(hit[0]):
        return None
    name = next(iter(options))
    if not _single_product(name):
        return None
    if (key(hit[0]) != key(name) and not re.fullmatch(
            r"(?=[a-z0-9._-]*[a-z])(?=(?:\D*\d){2})[a-z0-9._-]{4,}", hit[0])):
        return None
    tail = text[hit.end():].strip()
    if (not _QUESTION.search(tail) or not _TECH.search(tail)
            or not (_SIMPLE.fullmatch(tail) or _INSTALL.fullmatch(tail))):
        return None
    if resolve_catalog(query, [], catalog) != ("manual", [name]):
        return None
    return name


def _verify_explicit(query):
    from app.query_process.dialogue.alignment import load_alignment_config
    from kb.milvus_versions import current_versions_readonly
    settings, _ = load_alignment_config()
    with current_versions_readonly(settings) as catalog:
        name = _prefix(query, catalog)
    if not name:
        return []
    rows = subjects._exact_rows(settings, [name])
    return rows if len(rows) == 1 and rows[0]["name"] == name else []


@log_async_step
async def fast_subject(query, snapshot, owned):
    """意图调用之前尝试精确复核。未命中时不产生任何状态更新。"""
    if (snapshot["pending"] or owned or len(query) > 180 or _EXTERNAL.search(query)
            or _SERVICE.search(query) or _MULTIPLE.search(query) or PAIR.search(query.replace("对比度", ""))
            or subjects.refers_to_device(query) or catalog_scope(query)):
        return None
    rows = snapshot["confirmed_entities"]
    follow = _FOLLOW.fullmatch(query.strip())
    try:
        if (follow and snapshot["last_intent"] == "product_query" and snapshot["last_task_id"]
                and len(rows) == 1 and rows[0]["source"] == "milvus" and _single_product(rows[0]["name"])):
            previous = rows[0]
            verified = await asyncio.to_thread(subjects.verify_history_names, [previous["name"]])
            if (len(verified) == 1 and verified[0]["name"] == previous["name"]
                    and verified[0]["entity_id"] == previous["entity_id"]):
                record("subject_followup")
                return verified, previous["name"] + " " + query.strip()
        elif (not rows and not snapshot["last_task_id"] and not snapshot["revision"]
              and _model_identifiers(query) and _QUESTION.search(query) and _TECH.search(query)):
            verified = await asyncio.to_thread(_verify_explicit, query)
            if verified:
                record("subject_exact")
                return verified, query.strip()
    except Exception as exc:
        logger.warning("[p33.route] 主体复核不可用 | 回原流程 | 类型=%s", type(exc).__name__)
    record("subject_model")
    return None


def manual_only(original, updates):
    """明确、已核实的商品技术问答优先看本地手册。保留原问和改写中的外部请求。"""
    names = updates.get("item_names") or []
    entities = updates.get("confirmed_entities") or []
    plan = updates.get("retrieval_plan") or {}
    if (not 1 <= len(names) <= 2 or updates.get("intent_status") != "clear"
            or updates.get("intent_summary") != "product_query" or updates.get("memory_comparison")
            or [r["name"] for r in entities if r.get("source") == "milvus"] != names
            or not {"question_vector", "web_search"} <= set(plan.get("enabled_directions", []))):
        return False
    rewritten = updates.get("rewritten_query") or ""
    if any(_EXTERNAL.search(text) or _SERVICE.search(text)
           for text in (original, rewritten, re.sub(r"\s+", "", original + " " + rewritten))):
        return False
    # 商品名称本身包含“打印机”等类别词，不算用户的技术诉求。
    tail = rewritten
    for name in names:
        tail = tail.replace(name, "")
    return bool(_TECH.search(tail) or _FOLLOW.fullmatch(tail.strip()) or _SIMPLE.fullmatch(tail.strip()))


def deferred_term(state):
    """只对单一已确认的属性暂缓 HyDE，复杂问题仍并行发起。"""
    names = state.get("item_names") or []
    directions = (state.get("retrieval_plan") or {}).get("enabled_directions", [])
    # WEB 与原问并行时，等到 RRF 入口再补查会把 WEB 和 HyDE 的等待串起来。
    if (len(names) != 1 or "web_search" in directions or state.get("query_execution_mode") == "stub"
            or state.get("intent_status") != "clear" or state.get("memory_comparison")
            or not {"question_vector", "hyde_vector"} <= set(directions)):
        return ""
    q = state.get("rewritten_query", "")
    text = _LEAD.sub("", _plain(q))
    name = _plain(names[0])
    if not text.startswith(name) or len(q) > 160 or _EXTERNAL.search(q):
        return ""
    tail = text[len(name):].strip()
    hit = _FOLLOW.fullmatch(tail) or _SIMPLE.fullmatch(tail)
    if not hit or needs_query_plan(state):
        return ""
    return hit[1]


def literal_hit(state, term):
    """命中必须来自本轮原问分支的同型号生效正文，忽略标题、图片链接和目录。"""
    from app.query_process.manual_context import IMAGE
    branch = (state.get("retrieval_results") or {}).get("question_vector", {})
    if not term or branch.get("status") != "complete" or branch.get("query") != state["rewritten_query"].strip():
        return False
    needle = unicodedata.normalize("NFKC", term).casefold()
    for doc in branch["chunks"][:3]:
        if (doc.get("source_type") != "milvus" or doc.get("item_name") != state["item_names"][0]
                or not doc.get("import_version") or not doc.get("source_chunk_id")):
            continue
        headings = (doc.get("metadata") or {}).get("headings", [])
        text = IMAGE.sub("", doc.get("content", ""))
        if any(h in ("目录", "索引") for h in headings) or re.search(r"\.{4,}|…{2,}", text):
            continue
        text = unicodedata.normalize("NFKC", re.sub(r"<[^>]*>", " ", text)).casefold()
        # “可查看刷新率”不能覆盖“刷新率是多少”一类数值问法。
        suffix = r"(?![a-z0-9])"
        if re.search(r"多少|几个|多大|多高", state["rewritten_query"]):
            suffix += r"[^。；\n]{0,30}\d"
        if re.search(re.escape(needle) + suffix, text):
            return True
    return False
