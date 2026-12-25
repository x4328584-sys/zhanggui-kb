"""离线数值引用审计。只用本轮传入的片段，不修改回答，不发请求，不写业务日志。"""
from dataclasses import dataclass
import re
import unicodedata


_ALIASES = {
    "kg": "kg 千克 公斤", "g": "g 克", "mg": "mg 毫克",
    "m": "m 米", "km": "km 千米 公里", "cm": "cm 厘米 公分", "mm": "mm 毫米",
    "μm": "μm um 微米", "nm": "nm 纳米", "inch": "英寸 寸 inch inches ″",
    "m2": "平方米 平米 m2", "l": "升 l", "ml": "毫升 ml",
    "w": "w 瓦 瓦特 watts watt", "kw": "kw 千瓦", "mw": "mw 毫瓦",
    "wh": "wh 瓦时 瓦特小时", "kwh": "kwh 千瓦时", "mah": "mah 毫安时",
    "v": "v 伏 伏特", "mv": "mv 毫伏", "a": "a 安 安培", "ma": "ma 毫安",
    "hz": "hz 赫兹 赫", "khz": "khz 千赫兹", "mhz": "mhz 兆赫兹", "ghz": "ghz 吉赫兹",
    "nit": "nit nits 尼特 cd/m2", "db": "db db(a) 分贝", "dbm": "dbm",
    "temp": "°c 摄氏度 ℃", "percent": "% 百分比", "degree": "° 度",
    "min": "min 分钟", "ms": "ms 毫秒", "s": "s 秒 秒钟 sec", "h": "h 小时 hr",
    "day": "天 日", "month": "个月 月", "year": "年",
    "pages": "页 张", "ppm": "ppm 页/分钟 张/分钟 页/分 张/分", "ipm": "ipm 面/分钟",
    "dpi": "dpi 点/英寸", "pixel": "像素 px", "fps": "fps 帧/秒",
    "core": "核 核心", "thread": "线程", "bit": "位 bit", "unit": "个 颗 粒",
    "port": "口 端口", "gbps": "gbps gbit/s gb/s 千兆比特/秒",
    "mbps": "mbps mbit/s mb/s 兆比特/秒", "kbps": "kbps kbit/s kb/s",
    "gbyte": "gbyte/s", "mbyte": "mbyte/s", "kbyte": "kbyte/s",
    "gb": "gb 吉字节", "mb": "mb 兆字节", "tb": "tb 太字节", "kb": "kb 千字节",
    "gib": "gib", "mib": "mib", "tib": "tib", "kib": "kib",
    "currency": "元 人民币", "rpm": "rpm 转/分钟", "times": "次", "ratio": "倍",
}
_UNIT = {alias:name for name,words in _ALIASES.items() for alias in words.split()}
_UNITS = "|".join(re.escape(w) for w in sorted(_UNIT,key=len,reverse=True))
_NUM = r"[+\-]?\d{1,12}(?:\.\d{1,8})?"
_QUANTITY = re.compile(
    rf"(?<![a-z0-9_.])(?P<value>{_NUM})(?:\s*[x×*]\s*(?P<other>\d{{1,6}})"
    rf"(?:\s*[x×*]\s*(?P<third>\d{{1,6}}))?)?\s*(?P<unit>{_UNITS})(?![a-z0-9])"
    rf"|(?<![a-z0-9_.])(?P<resolution>\d{{2,5}}\s*[x×*]\s*\d{{2,5}})(?![a-z0-9])")
_HEADER_UNIT = re.compile(rf"(?:^|[（(/:\s])({_UNITS})\s*\)?$")
_RAW_NUMBER = re.compile(rf"{_NUM}")
_MARK = re.compile(r"\[\s*(?P<m>m)?\s*(?P<id>[0-9]{1,6})\s*\]")
_GAP = re.compile(r"未(?:明确|能|有|找到|能找到|直接|具体|予以|给出明确)*"
                  r"(?:说明|提及|提到|给出|提供|披露|列出|载明|标明|标注|确认|核实|记录|写明|描述)"
                  r"|无法(?:确认|确定|核实|判断|得知|查到|回答|验证)|资料不足|证据不足|没有(?:提供|说明|提到|写明|标注|记载|明确|给出|相关|数据)"
                  r"|不(?:清楚|确定|知道)|缺少(?:资料|证据|说明|相关|具体)|没(?:有)?(?:写|提及|查到|找到|说)"
                  r"|未(?:注明|列明|涉及|写出|公开|披露|明确|详述)|无法(?:给出|提供)|没(?:有)?提到|不详"
                  r"|无(?:法从|相关资料|明确|数据)|(?:not (?:specified|stated|provided)|unknown)\b")
_QUALIFIER = re.compile(r"(?:不支持|不具备|不等于|大于|小于|低于|高于|超过|超出|至少|至多|不超过|小于等于|[<>=≤≥~～至])\s*$")
_POST_REF = re.compile(r"([。.!！])\s*((?:\[\s*\d{1,6}\s*\]\s*)+)(?=$|[。.!！\n])")
_MULTI = re.compile(r"分别|各自|对比|比较|两款|两台|两种|[、;]|以及|还有|同时|和|与|及其")
_SENTENCE = re.compile(r"[。！？!?;\n]+|(?<!\d)\.(?=\s|$)")
_CLAUSE = re.compile(r"[,、。！？!?;|\n]")
_MODEL = re.compile(
    r"(?<![a-z0-9])(?=[a-z0-9-]{2,35}(?![a-z0-9-]))"
    r"(?:[a-z]{1,10}\d{0,5}-[a-z0-9]*\d[a-z0-9-]*|[a-z]{1,10}\d{1,7}[a-z0-9-]*)(?![a-z0-9-])")
_TECH_TOKEN = re.compile(r"(?:(?:usb|wifi|wi-fi|hdmi|ddr|lpddr|pcie|sata|rj|dp|ip|cat|type|bt)\d{1,2}|[ab][3456])$")
_MODEL_NUM = re.compile(r"(?<=[a-z0-9])[-_]\d{1,7}[a-z]+(?![a-z0-9])")
_URL = re.compile(r"https?://[^\s<>\]]+")
_DIGIT = re.compile("[0-9]")
_UNBOUND = re.compile(r"(?<![a-z0-9_.-])\d{1,12}(?:\.\d+)?(?![a-z0-9_.-])")
_NON_SPEC = re.compile(r"(?:步骤|第|图|表|页码|编号|型号|版本|目录|序号|档位)\s*$")
_PREF = re.compile(r"客户|你(?:的|说|曾|希望|提|想|要求)|预算|偏好|需求")
_ATTR = {
    "ram": "运行内存|内存容量|内存|运存|ram", "disk": "固态硬盘|存储容量|硬盘|固态盘|存储空间|机身存储|ssd|rom",
    "gpu": "显存|图形内存", "battery": "电池容量|电池电量|电池", "duration": "续航|使用时长",
    "weight": "净重|裸机重|机身重|重量|重约|重达|重量为|有多重|多重|质量", "gross": "毛重|含包装重量|包装重量",
    "height": "高度|机身高|多高", "width": "宽度|机身宽|多宽", "depth": "深度|机身深|多深",
    "thick": "厚度|机身厚|多厚", "length": "长度|线长|多长", "size": "屏幕大小|尺寸|对角线|几寸|多少寸",
    "temperature": "温度|工作温度", "humidity": "湿度", "area": "面积",
    "resolution": "分辨率|像素", "refresh": "刷新率|刷新频率|刷新速度|刷新|帧率",
    "brightness": "亮度", "delay": "响应时间|响应速度|延迟", "contrast": "对比度",
    "power": "功耗|功率|耗电功率", "energy": "耗电量|能耗|用电量", "voltage": "电压",
    "current": "电流", "noise": "噪声|噪音|声压级", "frequency": "主频|频段|频率|时钟",
    "speed": "打印速度|打印速率|每分钟打印|打印多快", "copy": "复印速度|复印速率",
    "scan": "扫描速度|扫描速率", "first_page": "首页输出时间|首张输出时间|首页打印时间",
    "tray": "进纸容量|进纸盒|纸盒容量|纸盒|进纸盘|进纸量", "output": "出纸容量|出纸盒|出纸盘|出纸量",
    "yield": "印量|寿命|打印量|月负荷", "lan": "网口数量|网口|网络端口|以太网接口",
    "usb": "usb接口|usb端口|usb口", "rate": "速率|带宽|网速|传输速度", "throughput": "吞吐量|吞吐率",
    "price": "价格|报价|售价|单价|多少钱", "cores": "核心数|核数|几个核心", "threads": "线程数",
    "warranty": "保修期|质保期|保修时间|质保时间|保修|质保",
    "led": "灯珠数量|灯珠|灯泡数量", "camera":"摄像头数量|摄像头数", "zoom":"变焦倍数|变焦",
    "firmware": "固件更新时间|更新日期|推送日期",
}
_ATTRIBUTE = re.compile("|".join(f"(?P<{key}>{patterns})" for key,patterns in _ATTR.items()))
_MOD = re.compile(r"待机|工作|运行|休眠|关机|空闲|满载|打印时|输入|输出|额定|最大|最低|最小|最高|典型|平均|黑白|彩色|单面|双面"
                  r"|蓝牙|bluetooth|nfc|wi-?fi|以太网|有线|无线|实测|标称|自动|手动|存储温度|存放|储存|光学|插值"
                  r"|(?<![a-z])(?:tcp|udp|wan|lan|vpn|twain|wia|ica)(?![a-z])")
_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr\s*>",re.S)
_CELL = re.compile(r"<t[hd]\b[^>]*>(.*?)</t[hd]\s*>",re.S)
_TAG = re.compile(r"<[^>]{1,256}>")
_TABLE = re.compile(r"<table\b[^>]*>.*?</table\s*>",re.S)
_SEPARATOR = re.compile(r"[\s|:\-]+")
_CN_NUM = re.compile(r"(?<![第零〇一二三四五六七八九十百千万两])([零〇一二三四五六七八九十百千两]{1,7})"
                     r"(?=千克|公斤|瓦|伏|赫兹|毫米|厘米|分钟|小时|秒|英寸|个月|年|页|张|颗|核|个(?:接口|端口|网口))")
_DIGITS = dict(zip("〇零一二三四五六七八九两","001234567892"))


def _chinese(match):
    text = match[1]
    if not re.search("[十百千]",text):
        return "".join(_DIGITS[c] for c in text)
    n = digit = 0
    for c in text:
        if c in _DIGITS:
            digit = int(_DIGITS[c])
        else:
            n += (digit or 1)*{"千":1000,"百":100,"十":10}[c]
            digit = 0
    return str(n+digit)


def _norm(text):
    # 大写 B 表示字节，小写 b 表示比特。NFKC 会把 ² 和全角字符变成常规形式。
    value = unicodedata.normalize("NFKC",(text or "").replace("，",",").replace("：",":"))
    value = re.sub(r"([kKmMgG])B/s",r"\1byte/s",value)
    value = value.lower().replace("−","-").replace("‑","-").replace("‐","-")
    if "://" in value:
        value = _URL.sub(" ",value)
    if "," in value:
        value = re.sub(r"(?<=\d),(?=\d{3}(?!\d))","",value)
    if "/" in value:
        value = re.sub(r"(?<=\d)\s*(?:页|张)\s*/\s*(?:分(?:钟)?|min)", "ppm",value)
    return _CN_NUM.sub(_chinese,value)


def _models(text):
    tokens = {m[0] for m in _MODEL.finditer(_MARK.sub(" ",text)) if not _TECH_TOKEN.fullmatch(m[0])}
    # 厂商品牌不能作为具体产品型号参与交集。共用品牌也不能让错引通过。
    return tokens - {"h3c"}


def _attrs(text):
    return [m.lastgroup for m in _ATTRIBUTE.finditer(text)]


def _attribute(text):
    attrs = _attrs(text)
    return attrs[-1] if attrs else None


def _mods(text):
    aliases = {"运行":"工作","最高":"最大","最低":"最小","bluetooth":"蓝牙","wi-fi":"wifi",
               "存储温度":"存放","储存":"存放"}
    return frozenset(aliases.get(m[0],m[0]) for m in _MOD.finditer(text))


_OPPOSITES = [frozenset(g.split()) for g in ("待机 工作 休眠 关机 空闲 满载", "输入 输出", "最大 最小 典型 平均 额定",
                                              "黑白 彩色","单面 双面","蓝牙 nfc wifi 以太网","有线 无线",
                                              "实测 标称","wan lan","twain wia ica","手动 自动","光学 插值")]


def _conflict(a,b):
    return any(a & g and b & g and not a & b & g for g in _OPPOSITES)


@dataclass(frozen=True)
class _Fact:
    value: str
    unit: str
    attr: str | None
    mods: frozenset
    models: frozenset


def _number(value):
    value = value.removeprefix("+")
    return value.rstrip("0").rstrip(".") if "." in value else value


def _quantities(text):
    # 如 B3-241H。负号及其后的数字都不能被误解为时长。
    safe = _MODEL_NUM.sub(lambda m:" "*len(m[0]),text) if "-" in text else text
    for match in _QUANTITY.finditer(safe):
        if match["resolution"]:
            value = re.sub(r"\s+","",match["resolution"]).replace("×","x").replace("*","x")
            unit = "resolution"
        else:
            value = "x".join(_number(x) for x in match.group("value","other","third") if x)
            unit = _UNIT[match["unit"]]
            if unit=="g" and value in {"2","3","4","5","6"} and (
                    re.search(r"网络|移动|通信|信号|制式|蜂窝|无线",text) or not re.search(r"重|质量|克",text)):
                continue
        yield match.start(),match.end(),value,unit


def _facts(text, models):
    for part in _CLAUSE.split(text):
        if not _DIGIT.search(part):
            continue
        cursor = 0
        for start,end,value,unit in _quantities(part):
            prefix = part[cursor:start]
            attr = None if _QUALIFIER.search(prefix) else _attribute(prefix)
            yield _Fact(value,unit,attr,_mods(prefix),models)
            cursor = end


def _cells(rows, models):
    """只使用同表同列单位与同一行的属性。孤立数字、跨表头、列宽错位不继承单位。"""
    if not rows:
        return
    headings = rows[0]
    has_header = not any(any(_quantities(c)) or _RAW_NUMBER.fullmatch(c) for c in headings)
    for i,row in enumerate(rows):
        if not row or (not i and has_header):
            continue
        header = headings if has_header and len(row)==len(headings) else []
        name = row[0]
        row_models = frozenset(_models(name)) or models
        for n,cell in enumerate(row):
            label = header[n] if header else ""
            value = cell
            if _RAW_NUMBER.fullmatch(cell):
                unit = _HEADER_UNIT.search(label) or _HEADER_UNIT.search(name)
                if unit and n:
                    value += unit[1]
                elif n and n+1<len(row) and row[n+1] in _UNIT:
                    value += row[n+1]
            prefix = (name+" " if n else "")+label+" "
            yield from _facts(prefix+value,row_models)


def _source(doc):
    raw = _norm(doc.get("text") or doc.get("content",""))
    models = frozenset(_models(_norm(doc.get("item_name",""))))
    facts = []
    ambiguous = "<table" in raw and (raw.count("<table")!=raw.count("</table") or
                                   "rowspan" in raw or "colspan" in raw)
    for table in _TABLE.finditer(raw):
        if "rowspan" in table[0] or "colspan" in table[0]:
            continue
        rows = [[_TAG.sub("",c).strip() for c in _CELL.findall(r)] for r in _ROW.findall(table[0])]
        facts.extend(_cells(rows,models))
    raw = _TABLE.sub("\n",raw)
    rows = []
    for line in raw.splitlines()+[""]:
        if "|" in line:
            if not _SEPARATOR.fullmatch(line):
                rows.append([c.strip() for c in line.strip().strip("|").split("|")])
            continue
        if rows:
            facts.extend(_cells(rows,models))
            rows = []
        if line:
            facts.extend(_facts(_TAG.sub(" ",line),models))
    return facts,models,ambiguous


def _verify(want, docs, refs, cache):
    if not refs:
        return "unsupported","uncited"
    if any(not 1<=i<=len(docs) for i in refs):
        return "unsupported","invalid_marker"
    weak = set()
    mismatch = set()
    for number in refs:
        doc = docs[number-1]
        if doc.get("source_type","milvus")!="milvus":
            weak.add("non_manual_source")
            continue
        if number not in cache:
            cache[number] = _source(doc)
        facts,models,ambiguous = cache[number]
        if models and want.models and not models & want.models:
            mismatch.add("wrong_model")
            continue
        if not facts or doc.get("context_truncated") or ambiguous:
            weak.add("incomplete_evidence")
        for fact in facts:
            if want.models and fact.models and not want.models & fact.models:
                mismatch.add("wrong_model")
                continue
            if want.value!=fact.value:
                if want.attr and want.attr==fact.attr and want.unit==fact.unit:
                    mismatch.add("different_value")
                continue
            if want.unit!=fact.unit:
                if want.attr and want.attr==fact.attr:
                    mismatch.add("different_unit")
                continue
            if want.attr and fact.attr and want.attr!=fact.attr:
                mismatch.add("wrong_attribute")
            elif _conflict(want.mods,fact.mods):
                mismatch.add("wrong_condition")
            elif not want.attr or not fact.attr:
                weak.add("unverified_attribute")
            elif want.models and not fact.models:
                weak.add("unverified_model")
            elif want.mods-fact.mods:
                weak.add("unverified_condition")
            else:
                return "supported","value_unit_attribute"
    if weak:
        return "review",sorted(weak)[0]
    for reason in ("wrong_attribute","wrong_condition","different_unit","different_value","wrong_model"):
        if reason in mismatch:
            return "unsupported",reason
    return "unsupported","value_not_cited"


def audit_answer(question,answer,documents,*,single_attribute=None):
    """返回脱敏计数和判定代码。引用编号从 1 开始，未知语义一律保留复核机会。"""
    question,body = _norm(question),_norm(answer)
    body = _POST_REF.sub(r"\2\1",body)
    q_attrs = set(_attrs(question))
    q_models = _models(question)
    single = (len(q_attrs)<=1 and len(q_models)<=1 and not _MULTI.search(question)) if single_attribute is None else bool(single_attribute)
    q_attr = next(iter(q_attrs)) if len(q_attrs)==1 else None
    gap = bool(_GAP.search(body))
    invalid = any(not 1<=int(m["id"])<=len(documents) for m in _MARK.finditer(body) if not m["m"])
    claims,cache = [],{}
    for sentence in _SENTENCE.split(body):
        if not sentence.strip():
            continue
        numbers = list(_quantities(sentence))
        markers = list(_MARK.finditer(sentence))
        for index,(start,end,value,unit) in enumerate(numbers):
            prev = numbers[index-1][1] if index else 0
            after = numbers[index+1][0] if index+1<len(numbers) else len(sentence)
            prefix = sentence[prev:start]
            local = _CLAUSE.split(prefix)[-1]
            attr = _attribute(local) or _attribute(prefix) or q_attr
            models = _models(prefix) or (q_models if len(q_models)==1 else set())
            # 单属性问题的限定条件贯穿整句，不能被回答中更笼统的“工作”等词覆盖。
            local_mods = _mods(local)
            scope = _mods(question) if single else frozenset()
            want = _Fact(value,unit,attr,local_mods | scope,frozenset(models))
            attached = [m for m in markers if end<=m.start()<after]
            if not attached and index==0 and len(numbers)==1:
                attached = [m for m in markers if m.end()<=start]
            refs = list(dict.fromkeys(int(m["id"]) for m in attached if not m["m"]))
            if not refs and any(m["m"] for m in attached):
                status,reason = ("review","memory_only") if _PREF.search(prefix) else ("unsupported","memory_not_manual")
            elif _GAP.search(local) or _GAP.search(_CLAUSE.split(sentence[end:after])[0]):
                status,reason = "review","uncertain_assertion"
            elif single and gap:
                status,reason = "unsupported","single_gap_extra_value"
            elif single and _conflict(scope,local_mods):
                status,reason = "unsupported","unasked_condition"
            elif single and q_attr and attr and q_attr!=attr:
                status,reason = "unsupported","unasked_attribute"
            elif q_models and models and not q_models & models:
                status,reason = "unsupported","wrong_model"
            elif len(models)>1:
                status,reason = "review","ambiguous_model"
            elif refs and (_QUALIFIER.search(local) or re.match(r"\s*(?:以上|以下|以内|左右|[~至])",sentence[end:])):
                status,reason = "review","qualified_value"
            elif not refs and index+1<len(numbers) and any(m.start()>after for m in markers):
                status,reason = "review","ambiguous_citation"
            else:
                status,reason = _verify(want,documents,refs,cache)
            claims.append(dict(index=len(claims)+1,status=status,reason=reason,citations=refs,
                               confidence="low" if status=="review" else "high"))
    counts = {k:sum(c["status"]==k for c in claims) for k in ("supported","unsupported","review")}
    reasons = list(dict.fromkeys(c["reason"] for c in claims))
    if invalid and "invalid_marker" not in reasons:
        reasons.append("invalid_marker")
    # 不给无单位数字或不带数值的定性回答发放数值通过标识。
    bare = False
    if not claims and (q_attrs or re.search(r"多少|几[个台张颗页年月日号次口]",question)):
        stripped = _MARK.sub(" ",body)
        bare = any(not _NON_SPEC.search(stripped[:m.start()]) and not stripped[m.end():].startswith(("、","款","台"))
                   for m in _UNBOUND.finditer(stripped))
        if bare:
            reasons.append("unverified_number")
    if invalid or counts["unsupported"]:
        status = "unsupported"
    elif counts["review"] or bare:
        status = "review"
    elif claims:
        status = "partial" if gap else "supported"
    else:
        status = "abstained" if gap else "not_applicable"
    return dict(status=status,confidence="low" if status in ("review","not_applicable") else
                "medium" if status in ("abstained","partial") else "high",
                has_gap=gap,single_attribute=single,invalid_marker=invalid,
                needs_review=bool(counts["review"] or bare),numeric_count=len(claims),
                supported_count=counts["supported"],unsupported_count=counts["unsupported"],
                review_count=counts["review"],uncited_count=sum(not c["citations"] for c in claims),
                reasons=reasons,claims=claims)
