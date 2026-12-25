"""实验性目录解析。只从当前生效全名和可核验的型号片段派生别名。"""
from collections import defaultdict
from functools import lru_cache
import re

from app.query_process.comparison import PAIR
from app.query_process.query_planning import _model_identifiers
from .manual_models import _BRAND, _SUFFIX, _forms, _plain, _TECH
from .scope_intent import comparison_prefix, needs_identification

_MODEL = re.compile(r"(?<![a-z0-9])([a-z]+[a-z0-9]*[-_.]?\d[a-z0-9._-]*)(?![a-z0-9])")
_VARIANT = re.compile(r"\s*(?:pro|plus|max|ultra|mini|se|gen\s*\d+)(?![a-z0-9])")
_REJECT = re.compile(r"退货|退了|已退|排除|除了|并非|(?<!是)不是|不要|另一台|换购|买过|之前|不再用|已卖")
# 只允许紧随操作词的否定，不剥离型号、品牌或设备否定。
_OPERATION = re.compile(r"(?:不是|不要)(?=(?:开机|启动|关机|登录|安装|运行|操作)时|(?:启用|禁用|扩展|共享|自动|手动)|(?:所有|每个)(?:人|用户|终端))")
_ACTION = re.compile(r"选择?哪(?:一)?(?:项|个选项|个模式|个菜单|个设置|种方式)|(?:配置|模式|方式|菜单|选项|按钮|设置|选项卡).{0,5}选哪")
_CONTEXT = re.compile(r"(?:支持|兼容|连接|外接|接入|开启|启用|使用)\s*(?:了|到)?\s*"
                      r"(?:华为分享|华为互传|华为电脑|联想电脑|H3C\s*网关)(?![a-z0-9])",re.I)


def key(value):
    return re.sub(r"\s+","",_plain(value))


def _models(name):
    text=_plain(name)
    for m in _MODEL.finditer(text):
        part=m[1]
        if sum(c.isdigit() for c in part)<2 or len(part)<4:
            continue
        tail=text[m.end():]
        extension=_VARIANT.match(tail)
        if extension:
            part+=extension.group()
        elif re.match(r"\s*(?:[a-z]{1,5}\b|通用机型|第\d+代)",tail) and not re.match(
                r"\s*(?:series|cable)\b",tail):
            # 目录里的字母后缀可能区分不同设备，不能自动截短。
            continue
        yield part


@lru_cache(maxsize=4)
def directory(names):
    aliases=defaultdict(set)
    for name in names:
        full=key(name)
        # 目录全称可以是带品牌的系列名，短的单字母型号仍需明确品牌。
        if len(full)>=5:
            aliases[full].add(name)
        # 标准名中的厂商前缀可以带上或省略，不能与另一个厂商交换。
        maker=_plain(name).split()[0]
        for form in _forms(name):
            k=key(form)
            if len(k)>=4 and sum(c.isdigit() for c in k)>=2:
                aliases[k].add(name)
        for part in _models(name):
            aliases[key(part)].add(name)
            if maker.isascii() and not _MODEL.fullmatch(maker) and len(maker)>2:
                aliases[key(maker+part)].add(name)
            # 合册第二个型号沿用首段完整系列前缀。
            if "/" in name or "&" in name:
                first=next(_models(name),None)
                if first:
                    prefix=_plain(name).partition(first)[0]
                    aliases[key(prefix+part)].add(name)
    if not aliases:
        return {},None
    forms=sorted(aliases,key=lambda s:(-len(s),s))
    pattern=r"(?<![a-z0-9])(?:"+"|".join(r"\s*".join(map(re.escape,s)) for s in forms)+r")(?![a-z0-9])"
    return aliases,re.compile(pattern)


def setting_choice(text):
    """菜单或设置的选择不进入购买推荐。"""
    return bool(_ACTION.search(text) and not re.search(r"选购|推荐|采购|想买|买哪|哪款|哪台",text))


def _mask_attributes(text):
    text=_CONTEXT.sub(" ",text)
    text=re.sub(r"(?<![a-z0-9])usb\s*[23](?:\.\d+)?\s*gen\s*[12](?:x[12])?(?![a-z0-9])"," ",text,flags=re.I)
    return _TECH.sub(" ",text)


def series_parts(query,name):
    """只处理同册确实列出的两个不同子型号，严格保留后缀。"""
    if not PAIR.search(query) or not re.search(r"[/&]",name):
        return []
    options=sorted(set(_models(name)),key=lambda t:-len(t))
    if len(options)<2:
        return []
    pattern=re.compile(r"(?<![a-z0-9])(?:"+"|".join(map(re.escape,options))+r")(?![a-z0-9])",re.I)
    hits=list(pattern.finditer(query))
    if len(hits)!=2 or key(hits[0][0])==key(hits[1][0]) or re.fullmatch(
            r"\s*[/&]\s*",query[hits[0].end():hits[1].start()]):
        return []
    return hits


def resolve_catalog(query,extracted,catalog):
    from .subjects import catalog_kinds,device_categories
    if needs_identification(query):
        return "ask",[]
    text=_plain(query)
    if not (PAIR.search(text) or re.search(r"如何|什么|怎么|哪|多少|几个|是否|支持|能否|设置|安装|\?",text)):
        return None
    aliases,rx=directory(tuple(sorted(catalog)))
    hits=list(rx.finditer(text)) if rx else []
    if not hits:
        return None
    if len(hits)>2:
        return "ask",[]
    names=[]
    rest=[]
    end=0
    for m in hits:
        options=aliases[key(m[0])]
        if len(options)!=1 or _SUFFIX.match(text[m.end():].lstrip()):
            return "ask",[]
        name=next(iter(options))
        prefix=text[end:m.start()]
        # 非目录品牌接在裸型号前，不能把陌生品牌默认为已知厂商。
        if (re.search(r"[a-z]{2,}\s+$",prefix)
                and not key(name).startswith(key(prefix.split()[-1]))):
            return "ask",[]
        rest.append(prefix)
        end=m.end()
        names.append(name)
    rest.append(text[end:])
    if len(names)==2 and PAIR.search(text):
        rest[0]=comparison_prefix(rest[0])
    # 限定于型号后的操作条件。前置排除语义、其他型号和冲突品牌一律不放行。
    if any(_REJECT.search(s) for s in rest[:-1]):
        return "ask",[]
    condition=_OPERATION.sub("",rest[-1])
    if _REJECT.search(condition):
        if len(names)==1 and "除了" in condition and not _model_identifiers(condition):
            return None
        return "ask",[]
    extra=_mask_attributes(" ".join(rest))
    if _model_identifiers(extra) or _BRAND.search(extra):
        return "ask",[]
    if len(names)==2 and not PAIR.search(text):
        return None
    if len(names)==1 and re.search(r"两款|两台|两个型号|相比较|与.+对比|和.+对比",text):
        return None
    kinds=set().union(*(catalog_kinds(n) for n in names))
    # 使用占位主机保留“的摄像头”等部件词的语法关系。
    check=_mask_attributes(rx.sub(" 这台",query.casefold()))
    if device_categories(check)-kinds and len(names)>1:
        return "ask",[]
    if device_categories(check)-kinds:
        return None
    for v in extracted:
        k=key(v)
        if not k or v in kinds or any(k in key(n) for n in names):
            continue
        if aliases.get(k,set()) & set(names) or not _mask_attributes(v).strip():
            continue
        if _model_identifiers(v) or _BRAND.search(v):
            return "ask",[]
        return None
    if len(names)==2 and names[0]==names[1]:
        if not series_parts(query,names[0]):
            return "ask",[]
        return "manual",names[:1]
    return ("manual_pair" if len(names)==2 else "manual"),names
