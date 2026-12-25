"""只从原句里完整、可逐字复核的型号生成手册范围。不能用相似度补齐型号后缀。"""
from collections import defaultdict
from functools import lru_cache
import re
import unicodedata

from app.query_process.comparison import PAIR
from app.query_process.query_planning import _model_identifiers

# 部分打印机目录只有型号。品牌关系已按品牌页和版权页复核，按整条标准名限定。
_LENOVO = frozenset({
    "LJ2268/LJ2268W", "M7268/M7268W", "LJ2680DN", "M7208W Pro",
    "CS2610DNW", "GC251 DNS", "Z35打印机", "Z26 MIC机型打印机", "Z26通用机型打印机",
})
_HEAD = re.compile(r"^(?:你好|您好|请问|请教|帮我查一下|我想问一下|我想知道|请帮我查|请查|请比较|对比一下|比较一下|对比|比较|关于|查看|查询|[，,：:\s]){0,6}")
_JOIN = re.compile(r"^\s*(?:和|跟|与|对比|相比|、|以及|比)\s*")
_GUARD = re.compile(r"(?<!是)不是|并非|排除|不要|除了|退货|换购|已退|另外一|还有一|之前|在用|家里|那台|那款|另一台|原来|还是|有没有别的")
_TECH = re.compile(r"(?<![a-z0-9])(?:a[345]|b5(?=纸)|f(?:[1-9]|1[0-2]))(?![a-z0-9])",re.I)
_BRAND = re.compile(r"联想|华为|奔图|华三|惠普|戴尔|佳能|兄弟|爱普生|华硕|小米|lenovo|huawei|pantum|h3c",re.I)
_SUFFIX = re.compile(r"^(?:[-_.+][a-z0-9]?|\+|(?:pro|plus|max|ultra|mini|se|gen\s*\d+)(?![a-z0-9])|升级版|增强版|青春版|旗舰版)")


def _plain(s):
    return unicodedata.normalize("NFKC",s).casefold().strip()


def _forms(name):
    """只允许厂家中英文名称、手册中的并列型号、完整系列名称等可逆形式。"""
    n = _plain(name)
    yield n
    if n.startswith("pantum "):
        base = n.removeprefix("pantum ")
        for brand in ("奔图","pantum",""):
            yield brand + base
            yield brand + base + "打印机"
    elif name in _LENOVO:
        for part in n.split("/"):
            base = part.removesuffix("打印机")
            for brand in ("联想","lenovo",""):
                yield brand + base
                yield brand + base + "打印机"
    elif n.startswith("huawei "):
        base = n.removeprefix("huawei ")
        if base.startswith(("matebook ","matestation ")):
            for part in base.split("&"):
                if part.startswith("b") and base.startswith("matebook "):
                    part = "matebook " + part
                yield part
                yield "华为" + part
                yield "huawei " + part
                if re.fullmatch(r"matebook [a-z]\d-\d{3}[a-z]?",part):
                    yield part.split()[1]
    elif n.startswith("h3c "):
        for brand in ("华三","h3c",""):
            base = n[4:]
            yield brand+base
            if "系列" in base:
                yield brand+base.replace("系列","")
            elif re.match(r"[a-z]+-?\d{3,}",base):
                yield brand+base.removesuffix("路由器")
    elif n.startswith("华为显示器 "):
        base = n.removeprefix("华为显示器 ")
        yield base
        yield "华为"+base
        yield base+"显示器"
        yield "华为"+base+"显示器"
    elif n.startswith("华为擎云 ") and re.fullmatch(r"[a-z]{1,3}\d{3}[a-z]?",n[5:]):
        yield n[2:]
        yield n[5:]


@lru_cache(maxsize=4)
def _directory(names):
    aliases = defaultdict(set)
    for name in names:
        for label in _forms(name):
            # 不接受 C3、C5 或孤立的品牌和宽泛系列。系列须带厂家及系列全称。
            key = re.sub(r"\s+","",label)
            if sum(c.isdigit() for c in key)<2 and not (
                    name.startswith("H3C ") and "系列" in name and key.startswith(("h3c","华三"))):
                continue
            aliases[key].add(name)
    # 只允许空白变化，型号内的连字符、字母和末尾 W、D、Pro 都不得被吞掉。
    patterns = tuple((re.compile(r"\s*".join(map(re.escape,k))+r"(?![a-z0-9])"),
                      k) for k in sorted(aliases,key=lambda k:(-len(k),k)))
    return aliases,patterns


def resolve_names(query, extracted, catalog, *, device_categories, catalog_kinds):
    """返回标准名、需要澄清或交回原流程。只接受句首连续的一至两个明确主体。"""
    text = _plain(query)
    if _GUARD.search(text) or not re.search(r"如何|怎样|怎么|哪|多少|什么|为何|为什么|多久|是否|能否|支持|默认|设置|故障|安装|卡纸|[?？]",text):
        return None
    aliases,patterns = _directory(tuple(sorted(catalog)))
    rest = _HEAD.sub("",text,count=1)
    found = []
    for _ in range(2):
        hit = next(((m,k) for rx,k in patterns if (m:=rx.match(rest))),None)
        if not hit:
            # 明示品牌与实际型号不一致。即便意图模型只抽到了裸型号也不应按该型号回退。
            brand = _BRAND.match(rest)
            if brand and any(rx.match(rest[brand.end():].lstrip()) for rx,_ in patterns):
                return "ask",[]
            return None
        m,k = hit
        if len(aliases[k])!=1:
            return "ask",[]
        name = next(iter(aliases[k]))
        found.append(name)
        rest = rest[m.end():].strip()
        if _SUFFIX.match(rest):
            return "ask",[]
        join = _JOIN.match(rest)
        if len(found)==2 or not join or not PAIR.search(text):
            break
        rest = rest[join.end():]
    if len(found)==2 and found[0]==found[1]:
        return "ask",[]
    if _BRAND.search(rest):
        return "ask",[]
    if _model_identifiers(_TECH.sub(" ",rest)):
        return ("ask",[]) if len(found)>1 else None
    if len(found)==1 and (PAIR.search(text) or re.search("两台|两款|两个型号",rest)):
        return None
    kinds = set().union(*(catalog_kinds(n) for n in found))
    if any(n in _LENOVO for n in found):
        kinds.add("打印机")
    if device_categories(query)-kinds:
        return ("ask",[]) if len(found)>1 else None
    for value in extracted:
        key = re.sub(r"\s+","",_plain(value))
        if value in kinds or (len(aliases.get(key,()))==1 and aliases[key] & set(found)):
            continue
        if not (len(key)>=3 and any(re.search(r"(?<![a-z0-9])"+re.escape(key)+r"(?![a-z0-9])",
                                             _plain(n)) for n in found)):
            return None
    return ("manual_pair" if len(found)==2 else "manual"),found
