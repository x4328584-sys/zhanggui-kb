"""在最终证据上按分问定位数值与限定条件，只给模型提供查阅索引。"""
import re
import unicodedata

from workflow_logging import log_step, logger


RULES = """
数值题按原顺序逐项独立查证，保留分项标签，每项一行。先确认部件、工况和测量方式，再取对应指标。
attribute_checks 是从各项允许的正文中按句或表格行查找限定条件和数值的索引，命中仍须核对原文。
某项的 candidate_markers 为空时，除非原文明示等义条件和对应值，否则该项只写“当前手册资料未说明该项。”到此结束。
缺口项绝不举例、补充其他参数、数值或引文。单问缺口时整条回复仅此一句。
操作模式或软件输出上限不能作为器件的原生规格。各有据项均须给出原值、单位、必要条件和紧邻的原片 citation_marker。
不抄原文脚注，不输出索引。非数值问题照常回答。
"""

NO_MATCH = """
本次索引没有找到该限定条件对应的数值。不要以其他情形的已知数值解释缺口。
若原文也没有直接依据，严格逐字输出“当前手册资料未说明该项。”，不复述题干、不给理由、不作对比、不要引文。
这一格式优先于前述点明缺失内容的要求。若还问了其他事项，请另行回答。
"""

MULTI_VALUE = """
多项时，对每个有依据的分项，照录对应原文的阿拉伯数字、精度和单位符号，保留范围、约数或上下限关系。
该项只需简短直答并引用来源，不要在这一行评价其他分项是否有依据。
"""

_NUMERIC = re.compile(
    r"多少|几(?:个|台|次|档|级|倍|张|页|度|米|克|斤|瓦|伏|安|赫|寸|秒|分钟|小时|天|年)"
    r"|百分之几|多(?:大|长|宽|高|重|厚|快)|上限|下限|阈值|数值|参数值"
    r"|(?:分辨率|功耗|功率|速率|电压|温度|容量|电量|尺寸|重量|电流|频率|时长|速度)呢"
)
# 只追踪可区分同量纲事实的条件。缺少这些字面线索不能证明产品不具备某功能。
_FACETS = (
    "原生|原始规格|固有|本征|物理分辨率|光学分辨率|native",
    "光学|optical", "插值|interpolat(?:ed|ion)", "实测|测试结果",
    "吞吐量|吞吐率|throughput", "睿频|turbo", "满载|全负载", "空闲|闲置",
    "静音|安静|低噪", "待机|standby", "休眠|睡眠|sleep", "关机|断电|停机",
    "(?<!最)低电量|低电(?:提示|警告|报警)|电量(?:低|不足)", "过热|过温",
    "自动|auto", "手动|手工|manual", "存放|存储环境|储存|贮存",
    "全双工|full[- ]duplex", "半双工|half[- ]duplex", "无线|wi-?fi", "有线|以太网",
    "蓝牙|bluetooth", "黑白|单色", "彩色|全彩", "单面", "双面",
    "净重|裸机重", "毛重|含包装", "输入|input", "输出|output",
)
_TERMS = tuple(re.compile(pattern) for pattern in _FACETS)
_TECH = re.compile(r"(?<![a-z])(?:cpu|gpu|usb|hdmi|nfc|lan|wan|tcp|udp|vpn|wia|ica|twain)(?![a-z])")
_SKIP = re.compile(r"(?:排除|不考虑|不含|不算|忽略)[^，,。;；\n]*[,，;；]")
_SPLIT = re.compile(r"[？?；;\n]+")
_CONJUNCTION = re.compile(r"以及|和|与|、|及(?!时|格)")
_DISTRIBUTIVE = re.compile(r"分别|各自|各有|各为|各是|各多少")
_ROW = re.compile(r"</tr\s*>|[。！!？?；;]+|(?<=\|)[ \t]*\n|\n[ \t]*(?=\|)", re.I)
_TAG = re.compile(r"<[^<>]{1,256}>")
# 仅在提问明确单位时过滤其他量纲，避免把别的表的数值或孤立序号误作候选。
_UNITS = tuple(re.compile(r"(?<![a-z])(?:" + group + r")(?![a-z])") for group in (
    "百分之|百分比|%", "°c|摄氏度", "dpi|点/英寸", "db|分贝",
    "mbps|mbit/s|兆比特/秒", "gbps|gbit/s|千兆比特/秒",
    "v|伏特?", "w|瓦特?", "ma|毫安(?!时)", "mah|毫安时", "hz|赫兹",
    "mm|毫米", "cm|厘米", "kg|公斤|千克", "ppm|页/分钟",
))
_NUMBER = re.compile(r"\d")
_LABEL = re.compile(r"^\s*(?:[一-龥a-z]|\d{1,3})[.、:：]\s*", re.I)


def _norm(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _qualifiers(text):
    return {rx.pattern: m[0] for rx in _TERMS if (m := rx.search(text))} | {
        word: word for word in _TECH.findall(text)
    }


def _numeric_rows(text):
    # 不计 HTML 行列属性、图片地址及脚注中的数字。表头和合并格仍由原片判断。
    text = re.sub(r"https?://[^\s)]+|\[\s*\d+\s*\]", " ", text)
    for row in _ROW.split(text):
        plain = _norm(_TAG.sub(" ", row))
        if _NUMBER.search(plain):
            yield set(_qualifiers(plain)), {unit for unit in _UNITS if unit.search(plain)}


def _questions(payload):
    if payload.get("subquestions"):
        for task in payload["subquestions"]:
            if task["coverage"] == "supported":
                yield task["query"], task["item_names"], task["evidence_numbers"], task["id"]
    else:
        yield (payload["original_query"] or payload["rewritten_query"], payload["item_names"],
               [d["number"] for d in payload["documents"]], None)


def _conditions(text):
    """并列工况各自查找，无法拆清的显式多问不提示单项缺失。"""
    parts = _CONJUNCTION.split(text)
    if len(parts) > 1:
        groups = [_qualifiers(part) for part in parts]
        if all(groups) and len({frozenset(g) for g in groups}) == len(groups):
            return groups
        if _DISTRIBUTIVE.search(text):
            return []
    return [_qualifiers(text)]


@log_step
def attribute_prompt(payload):
    """仅对数值分问构建有限的定位提示，不删证据、不判定答案、不替换原序号。"""
    checks, rows = [], {}
    numeric = False
    docs = {doc["number"]: doc for doc in payload["documents"]}
    for query, names, allowed, task_id in _questions(payload):
        if not _NUMERIC.search(query):
            continue
        if len(names) > 1 or any(docs[n]["source"] != "milvus" for n in allowed):
            continue
        numeric = True
        for name in names:
            query = query.replace(name, "")
        for part in _SPLIT.split(query):
            if not _NUMERIC.search(part) or len(part) > 256 or len(checks) >= 6:
                continue
            text = _norm(_SKIP.sub("", _LABEL.sub("", part)))
            groups = _conditions(text)
            units = {unit for unit in _UNITS if unit.search(text)}
            if len(units) > 1 or len(groups) + len(checks) > 6:
                continue
            for terms in groups:
                if not (terms or units) or len(terms) > 8:
                    continue
                markers = []
                for n in allowed:
                    if n not in rows:
                        rows[n] = list(_numeric_rows(docs[n]["text"]))
                    if any(terms.keys() <= found and units <= present for found, present in rows[n]):
                        markers.append(docs[n]["citation_marker"])
                check = {"question": part.strip(), "qualifiers": list(dict.fromkeys(terms.values())),
                         "candidate_markers": markers}
                if task_id:
                    check["subquery_id"] = task_id
                checks.append(check)
    logger.info("[attribute_prompt] 数值分问=%s | 定位项=%d | 无同句候选=%d | 扫描片数=%d",
                numeric, len(checks), sum(not c["candidate_markers"] for c in checks), len(rows))
    if not numeric:
        return payload, ""
    hint = NO_MATCH if (len(checks) == 1 and not checks[0]["candidate_markers"]
                        and not payload.get("subquestions")) else ""
    if len(checks) > 1:
        hint = MULTI_VALUE
    return {**payload, "attribute_checks": checks}, RULES + hint
