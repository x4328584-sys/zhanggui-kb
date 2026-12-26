"""仅在独立实验配置下补全唯一商品。目录和客户记忆均不能提供商品参数。"""
import re
import unicodedata

from app.query_process.dialogue.consistency import PRODUCT_CATEGORIES, catalog_scope
from app.query_process.comparison import PAIR
from app.query_process.query_planning import _model_identifiers
from workflow_logging import logger, log_step

# 只接受明确的设备指代。多台、所指类别冲突或未知旧型号时不能猜。
_REFERENCE = re.compile(r"(?:之前|上次|以前|买过|买的|在用|家里|我家|我的|原来|那台|那款|那部|那块|现用|我们(?:公司|办公室)的)")
_REQUEST = re.compile(r"怎么|如何|哪|多久|什么|多少|能否|能不能|是否|是不是|可不可以|支持|步骤|方法|故障|功耗|耗电|尺寸|安装|操作|吗[？?]?$")
_OLD_SIDE = re.compile(
    r"(?:^|[，,。；;\s、]|跟|与|和|比|请问|一下|看看|把|将)"
    r"(?:(?:(?:我家里|我家|我|家里)?(?:原来|以前|之前|上次|现在|目前|一直)?"
    r"(?:正在用|在用|买过|购买|买|现用|用)?的?)那(?:台|款|部|个|块)"
    r"|(?:我家里|我家|我|家里)?(?:(?:之前|上次|原来|以前|现在|目前|一直)"
    r"(?:正在用|在用|用|买|购买)?|正在用|在用|买过|现用|用|买)的"
    r"|我家里的|家里的|我家的|我的|我家)")
_PREDICATE = re.compile(
    r"[，,。；;、？?]|跟|与|和|分别|各自|对比|相比|比较|区别|差异|有(?:何|什么|哪些)|"
    r"是不是|是否|一不一样|一样|谁更|哪[一台款个]|能否|怎么|如何|差多少|比|更[轻重快慢高低]|的")
_PARTS = frozenset({"处理器","显卡","硬盘","摄像头","耳机","电机","控制器","传感器","电源"})
_PART_LIST = "|".join(sorted(_PARTS))
_HOST = r"(?:电脑|笔记本|手机|平板|显示器|打印机|服务器|电视|路由器|相机)"
_COMPONENT = rf"(?:移动硬盘|{_PART_LIST})"
_ATTACHED = re.compile(rf"({_HOST})\s*{_COMPONENT}(?:\s*(?:和|与|、|/|及)\s*{_COMPONENT})*")
_PART_ATTRIBUTES = re.compile(
    rf"(?:内置|自带|搭载|配备|集成|配套|的)(?:的)?\s*{_COMPONENT}"
    rf"(?:\s*(?:和|与|、|/|及|，)\s*{_COMPONENT})*")
_RETIRED = re.compile(r"(?:已(?:经)?|刚|之前)?退(?:了|掉|货了)|不再用|已卖|已经卖掉")
_GENERIC = {"设备","产品","工具","仪器"}

# 时间副词须与动作连用，否则“新华为”等未知品牌可能被当作已知品牌。
# 只剥一次句首。“在用的是”必须先于“在用”，品牌中间的字不能删。
_OWNED_LEAD = re.compile(
    r"^(?:请问|请教)?(?:我们|我|客户)?(?:家里|家|办公室|公司|团队)?"
    r"(?:(?:之前|上次|以前|刚刚|刚|现在|目前|正在|新)?"
    r"(?P<action>在用的是|用的是|在用|正在用|买过|买了|购买了|购买|有一台|有款|买的)"
    r"|(?:之前|上次|以前|原来)?)"
    r"的?(?:那台|那款|那部|那块|一台|一款|一个)?"
)


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def explicit(text, catalog):
    """要求完整的品牌与型号出现在原句，短型号单独出现不推断商品。"""
    q = compact(text)
    return [n for n in catalog if _model_identifiers(n) and len(compact(n))>=4 and
            re.search(r"(?<![a-z0-9])"+re.escape(compact(n))+r"(?![a-z0-9]|[-_.][a-z0-9])",q)]


def categories(text):
    return {c for c in PRODUCT_CATEGORIES if c not in _GENERIC and c in text}


def catalog_kinds(name):
    """只对可辨识的商品系列补品类，不从问题中的功能词猜产品。"""
    kinds = categories(name)
    if "笔记本" in kinds or re.search(r"\bMateBook\b|华为擎云\s*(?:HM|G|L|S)\d{3}",name,re.I):
        kinds.update(("笔记本","电脑"))
    if re.search(r"\bMateStation\b|台式机|华为擎云\s*(?:W|B)\d{3}",name,re.I):
        kinds.add("电脑")
    if re.search(r"华为擎云\s*C5e?(?![a-z0-9])",name,re.I):
        kinds.add("平板")
    if re.search(r"华为擎云\s*M272Q(?![a-z0-9])",name,re.I):
        kinds.add("显示器")
    if re.search(r"华为擎云\s*P5\s*激光|联想至像\s*(?:CS407|Z1|CM407/CM408)(?![a-z0-9])|"
                 r"\b(?:PixLab B5|Pantum P\d{4}D?|LJ2268W?|LJ2680DN|M7208W|M7268W?)\b", name,re.I):
        kinds.add("打印机")
    return kinds


def _old_descriptor(query):
    mention = _OLD_SIDE.search(query)
    if not mention:
        return None
    tail = _PREDICATE.split(query[mention.end():],maxsplit=1)[0].strip()
    return _ATTACHED.sub(r"\1",tail)


def _description_ok(descriptor, name):
    if not descriptor:
        return True
    kinds = categories(descriptor)
    if kinds - catalog_kinds(name):
        return False
    value = compact(descriptor)
    if value in compact(name):
        return True
    for kind in sorted(kinds,key=len,reverse=True):
        value = value.replace(kind,"")
    if not value:
        return bool(kinds)
    brand = compact(name).replace("huawei","华为")
    value = value.replace("huawei","华为")
    return brand.startswith(value) and (len(value)>=2 or brand==compact(descriptor))


def device_categories(query):
    """问题里的动作对象和复合部件不一定是要选型的商品。仅处理明确的操作语境。"""
    # “我的摄像头”是主体，“电脑的摄像头”是部件。前者不得被无条件抹掉。
    def strip_attribute(match):
        head = query[:match.start()].rstrip()
        if match.group().startswith("的") and not (
                head.endswith(PRODUCT_CATEGORIES) or re.search(r"(?:两款|两台|这款|这台|那台|那款|[a-z0-9])$",head,re.I)):
            return match.group()
        return ""
    query = _ATTACHED.sub(r"\1",query)
    query = _PART_ATTRIBUTES.sub(strip_attribute,query)
    # 仅把已经指明主机后的外接动作作为属性。“我的耳机怎么连接”仍然询问耳机本身。
    def strip_peripheral(match):
        lead = query[:match.start()]
        if categories(lead) or _model_identifiers(lead) or re.search(r"那台|这台|两台",lead):
            return ""
        return match.group()
    query = re.sub(r"(?:外接|连接|插上|插入|接入|接上|接)(?:移动硬盘|硬盘|耳机|摄像头)"
                   r"(?!型号|产品|设备)", strip_peripheral,query)
    kinds = categories(query)
    if "电源" not in kinds:
        return kinds
    # “我家那台电源”保留主体；“那台首次开机要连接电源吗”询问的是操作。
    rest = re.sub(r"(?:连接|连上|接通|接上|插上|插好|断开|拔掉|拔下|接)\s*电源"
                  r"|电源(?:键|按钮|开关|连接要求|连接方式)", "",query)
    if re.search(r"开机|启动|关机|充电",query):
        rest = re.sub(r"电源适配器", "",rest)
    if "电源" not in rest:
        kinds.discard("电源")
    return kinds


def _comparison(query):
    return bool(PAIR.search(query) and _OLD_SIDE.search(query) and _model_identifiers(query))


# 只取选购动作直接指向的设备。量词、后句里的旧机名或“电脑壁纸”的前缀都不能单独放开目录。
_PURCHASE_TARGETS = "|".join(map(re.escape, (*PRODUCT_CATEGORIES, "笔记本电脑", "新机", "机器", "机型")))
_DEVICE_PURCHASE = re.compile(
    r"(?<![切交])(?:以旧换新|换购|(?:换购|换|买|配|选购|推荐)(?:另?一?[台部款个辆])?"
    r"(?:[^，。！？,;；!?和与跟比]{1,12}的)?(?:新款?|新的)?"
    rf"(?:{_PURCHASE_TARGETS}))"
    r"(?=$|[\s，。！？,;；!?和与跟比]|对比|相比|来对照)"
)
_NO_PURCHASE = re.compile(r"(?:不[想要]|不打算|不准备|不需要|不考虑|并非|不是|无需|不)(?:想|要|再|打算)?$")


def open_comparison(query, *, legacy_old=None):
    """明确选购设备并比较。旧配置允许原问点名旧机，不把模式切换当换购。"""
    purchase = _DEVICE_PURCHASE.search(query)
    if not purchase or _NO_PURCHASE.search(query[:purchase.start()].rstrip()) or not PAIR.search(query):
        return False
    identifiers = _model_identifiers(query)
    if legacy_old:
        return bool(not (identifiers - _model_identifiers(legacy_old))
                    and (_REFERENCE.search(query) or legacy_old in query or identifiers))
    return bool(_REFERENCE.search(query) and not identifiers)


def refers_to_device(query):
    return bool(not catalog_scope(query) and (
        (_REFERENCE.search(query) and not _model_identifiers(query)) or _comparison(query)))


def rejects_prior_device(query):
    return bool((_REQUEST.search(query) or PAIR.search(query)) and (_RETIRED.search(query)
                or (re.search(r"(?<!是)不是|并非|不要用",query) and _REFERENCE.search(query))))


def _device_tail(text, *, require_action=False):
    value = compact(text)
    lead = _OWNED_LEAD.match(value)
    if require_action and not lead["action"]:
        return None
    return value[lead.end():]


def _matches_description(text, target):
    """类别前只允许明确的指代词或与标准名称一致的品牌，陌生品牌不靠历史补齐。"""
    for kind in device_categories(text):
        prefix = text.partition(kind)[0]
        if re.search(r"(?:配|换|买|推荐)(?:一)?(?:台|款)",prefix) and re.search(
                r"跟|与|和|比较|相比",text):
            prefix = re.split(r"(?:配|换|买|推荐)(?:一)?(?:台|款)",prefix)[-1]
            prefix = re.sub(r"^(?:合适|适合|安静|静音|节能|新)的?", "", prefix)
        brand = _device_tail(prefix)
        if brand and brand != compact(target.partition(kind)[0]):
            return False
    return True


def choose(query, extracted, catalog, owned=()):
    """返回动作与待复核的标准名。owned 是当前客户的 (原句, 本轮召回且有效) 序列。"""
    if rejects_prior_device(query):
        return "ask",[]
    if PAIR.search(query) and not catalog_scope(query):
        direct = explicit(query,catalog)
        if len(direct)>=2:
            if (len(direct)!=2 or not _pair_consistent(query,extracted,direct)
                    or re.search(r"排除|除了|不要|并非|(?<!是)不是",query)):
                return "ask",[]
            return "explicit_pair",sorted(direct,key=lambda n:compact(query).find(compact(n)))
        if _comparison(query):
            return _choose_pair(query,extracted,catalog,owned)
    if open_comparison(query):
        kinds = device_categories(query)
        target = _unique_owned(kinds,catalog,owned)
        if (target and _description_ok(_old_descriptor(query),target)
                and all(n in kinds or compact(n) in compact(target) for n in extracted)):
            return "owned",[target]
        return "ask",[]
    if (not _REQUEST.search(query) or catalog_scope(query)
            or re.search(r"两台|两款|分别|各自|对比|还是|另外一|另一台|(?<!是)不是|不要用|除了|排除",query)):
        return None
    # 品类作主语、紧跟操作问法时，工具名有时也被意图模型提成第二个商品。
    # 此时只展示目录候选；真正多商品或已给出型号的问题仍走原有对齐流程。
    if len(extracted)>1:
        if (_model_identifiers(query) or len(device_categories(query))!=1
                or re.search(r"比较|区别|两种|以及|还有|同时|、",query)
                or any(compact(n) in compact(query) for n in catalog)):
            return None
        kind = next(iter(device_categories(query)))
        if not re.match(r"^(?:请问|你好)?"+re.escape(kind)+r"(?:怎么|如何|能否|是否)",query):
            return None
    direct = explicit(query,catalog)
    if direct:
        if (len(direct)==1 and not (_model_identifiers(query)-_model_identifiers(direct[0]))
                and not (device_categories(query)-categories(direct[0]))
                and all(compact(n) in compact(direct[0]) for n in extracted)):
            return "explicit",direct
        return None
    if _model_identifiers(query):
        return None
    kinds = device_categories(query)
    if refers_to_device(query):
        target = _unique_owned(kinds,catalog,owned)
        if (target and _matches_description(query,target) and
                all(compact(n) in compact(target) or n in kinds for n in extracted)):
            return "owned",[target]
        return "ask",[]
    # 品类词即使只命中一台也只能建议用户选择。别名、品牌和显式型号保留原通路。
    for kind in sorted(kinds,key=len,reverse=True):
        head = re.match(r"^(?:请问|你好|怎么|如何|请教一下|这个|这台|这款)*"+re.escape(kind),query)
        if head and (len(kinds)==1 or re.match(r"(?:怎么|如何|能否|是否)",query[head.end():])):
            options = [n for n in sorted(catalog) if kind in n]
            return ("suggest",options) if 1<=len(options)<=3 else ("ask",[])
    return None


def _unique_owned(kinds,catalog,owned):
    matched, recalled = set(), set()
    for fact,active in owned:
        if kinds and catalog_kinds(fact) and not kinds.intersection(catalog_kinds(fact)):
            continue
        names = explicit(fact,catalog)
        if not names:
            ids = _model_identifiers(fact)
            if len(ids)==1 and len(next(iter(ids)))>=4:
                tail = _device_tail(fact,require_action=True)
                names = [n for n in catalog if tail and ids.issubset(_model_identifiers(n))
                         and compact(n).endswith(tail)]
        if (len(names)!=1 or re.search(r"并非|不是|不再|没买|已退|已卖|淘汰|闲置",fact)
                or _RETIRED.search(fact) or _model_identifiers(fact)-_model_identifiers(names[0])
                or not _matches_description(fact,names[0])):
            return None
        canonical = names[0]
        if kinds:
            actual = catalog_kinds(canonical)|catalog_kinds(fact)
            if not actual:
                # 未知品类无法安全排除为另一台同类设备。
                return None
            if not kinds.issubset(actual):
                continue
        matched.add(canonical)
        if active:
            recalled.add(canonical)
    if len(matched)==1 and matched==recalled:
        return next(iter(matched))
    return None


def supporting_fact(target, facts):
    """只把已经复核的主体映射到一条确实被召回的所有权原句。"""
    for fact in facts:
        if (fact["category"]=="owned_item"
                and _unique_owned(set(),[target],[(fact["text"],True)])==target):
            return fact["id"]
    return None


def _pair_consistent(query,extracted,pair):
    kinds = set().union(*(catalog_kinds(name) for name in pair))
    ids = set().union(*(_model_identifiers(name) for name in pair))
    cleaned = re.sub(r"按(?:下|住)?\s*F(?:[1-9]|1[0-2])(?![A-Za-z0-9])","",query,flags=re.I)
    # 旧机主语已单独复核；“相比，摄像头如何”里的部件是比较维度。
    attributes = re.sub(rf"(?:相比|对比|比较|两款|两台|它们)(?:起来)?[，,：:\s]*"
                        rf"(?:{_PART_LIST})(?:\s*(?:和|与|、|/|及)\s*(?:{_PART_LIST}))*",
                        " ",query)
    described = device_categories(attributes)
    if _model_identifiers(cleaned)-ids or described-kinds:
        return False
    # 意图模型可能额外提取了纯品类、旧机指代或明显的部件名。
    for n in extracted:
        if n in kinds or any(compact(n) in compact(target) for target in pair):
            continue
        if n in _PARTS and n in query and n not in described:
            continue
        if n in query and _OLD_SIDE.match(n) and _old_descriptor(n) in ("",*kinds):
            continue
        return False
    return True


def _choose_pair(query,extracted,catalog,owned):
    # 一侧必须在本轮明确给出，另一侧来自全量核对过的唯一有效设备。
    direct = explicit(query,catalog)
    descriptor = _old_descriptor(query)
    if descriptor is None or len(direct)!=1 or re.search(r"排除|除了|不要|另一台|并非",query):
        return "ask",[]
    new = direct[0]
    kinds = categories(descriptor)
    if not kinds:
        kinds = catalog_kinds(new)
        if "电脑" in kinds:
            kinds = {"电脑"}  # “那台”没有区分台式机和笔记本，不能替用户排除其中一台。
    old = _unique_owned(kinds,catalog,owned)
    if not old or old==new or not _description_ok(descriptor,old):
        return "ask",[]
    if not _pair_consistent(query,extracted,(old,new)):
        return "ask",[]
    return "owned_pair",[old,new]


def _exact_rows(settings, names):
    from .alignment import milvus_client, query_item_entities, inspect_item_collection
    if not names:
        return []
    client = milvus_client.get_client(settings)
    inspect_item_collection(client,settings)
    rows = []
    for name in names:
        hits,capped = query_item_entities(client,settings,name,"exact")
        if capped or len(hits)!=1:
            return []
        rows.append(hits[0])
    return rows


@log_step
def verify_history_names(names):
    """推荐与确认序号仅指向当前仍生效的唯一标准名，不接受别名和相似命中。"""
    from kb.milvus_versions import VersionRegistry
    from .alignment import load_alignment_config
    settings,_ = load_alignment_config()
    registry = VersionRegistry(settings)
    with registry.transaction() as db:
        catalog = {r[0] for r in db.execute("SELECT item FROM active WHERE scope=?", (registry.scope,))}
    if not set(names) <= catalog:
        return []
    return _exact_rows(settings,names)


@log_step
def resolve(query, extracted, owned):
    """从当前生效目录筛选，再按标准名精确核对 Milvus，禁止用相似度替用户作选择。"""
    from kb.milvus_versions import VersionRegistry
    from .alignment import load_alignment_config
    settings,_ = load_alignment_config()
    registry = VersionRegistry(settings)
    with registry.transaction() as db:
        catalog = [r[0] for r in db.execute("SELECT item FROM active WHERE scope=?", (registry.scope,))]
    from app.query_process.tuning import current_query_tuning
    tuning = current_query_tuning()
    picked = None
    if (getattr(tuning,"catalog_mentions",False) and not catalog_scope(query)
            and not _OLD_SIDE.search(query) and not rejects_prior_device(query)):
        from .catalog_mentions import resolve_catalog
        picked = resolve_catalog(query,extracted,catalog)
        logger.info("[subject.resolve] 目录扫描=%s | 意图提取数=%d",picked[0] if picked else "pass",len(extracted))
    if not picked:
        picked = choose(query,extracted,catalog,owned)
    # 已购指代、完整名称直达、候选确认保持原优先级。仅对原流程未决的明确型号做扩展。
    if not picked and not catalog_scope(query) and not _OLD_SIDE.search(query):
        from .manual_models import resolve_names
        if tuning and tuning.manual_names:
            picked = resolve_names(query,extracted,catalog,device_categories=device_categories,
                                   catalog_kinds=catalog_kinds)
    if not picked:
        return None
    kind,names = picked
    rows = _exact_rows(settings,names)
    if names and not rows:
        return "ask",[]
    logger.info("[subject.resolve] 分支=%s | 复核数=%d",kind,len(rows))
    return kind,rows
