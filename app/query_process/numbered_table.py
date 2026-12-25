"""仅对明确图中编号，以同节、同版、唯一对应的编号表替换纯图片。"""
from collections import defaultdict
from pathlib import Path
import re
import time
import traceback
import unicodedata

from app.query_process import manual_context as ctx
from workflow_logging import logger

# 编号必须由原始问题给出。型号、尺寸、普通次数均不能独自触发。
_NUMBER = re.compile(r"(?:编号|序号|标号|标注|图中)\s*[:#]?\s*([1-9][0-9]{0,2})(?![a-zA-Z0-9./-])"
                     r"|(?<![a-zA-Z0-9./-])([1-9][0-9]{0,2})\s*号(?!码|型|线|楼|房|车)")
_CELL = re.compile(r"<t[dh]\b[^>]*>(.*?)</t[dh]\s*>", re.I | re.S)


def requested_number(question):
    if not isinstance(question, str) or len(question) > 16000:
        return None
    text = unicodedata.normalize("NFKC", question)
    if re.search(r"分别|各自|对比|比较|两(?:款|台|种)|相比|区别|[0-9]月\s*\d+号", text):
        return None
    matches = list(_NUMBER.finditer(text))
    if len(matches) != 1:
        return None
    match = matches[0]
    if match[2] and not re.search(r"图|标记|标识|面板|外观|侧面|正面|背面|位置", text):
        return None
    if (re.search(r"\d\s*(?:和|与|及|、|,|到|至|~)\s*$", text[:match.start()])
            or re.match(r"\s*(?:和|与|及|、|,|到|至|~)\s*\d", text[match.end():])
            or re.match(r"\s*(?:[a-zA-Z]|毫米|厘米|米|秒|分钟|小时|次|个|年|月|日|瓦|度|%)", text[match.end():])):
        return None
    return match[1] or match[2]


def numbered_table(text, number):
    """一个表内首列为唯一递增编号，命中行必须另有非空说明单元格。"""
    matches = 0
    for table in ctx.TABLE.findall(text):
        labels = []
        for row in ctx.ROW.findall(table):
            cells = _CELL.findall(row)
            if len(cells) < 2:
                continue
            label = unicodedata.normalize("NFKC", cells[0]).strip()
            if (re.fullmatch("[1-9][0-9]{0,2}", label)
                    and re.sub(r"<[^>]*>|\s+", "", "".join(cells[1:]))):
                labels.append(int(label))
        if len(labels) >= 2 and sorted(set(labels)) == labels and int(number) in labels:
            matches += 1
    return matches == 1


def _picture(doc):
    return (doc.get("source") == "local" and ctx._key(doc) and not doc.get("context_truncated")
            and ctx.IMAGE.search(doc["text"]) and not ctx.IMAGE.sub("", doc["text"]).strip())


def replace_picture(selected, ranked, question, names, policy, score, choose):
    """只使用已确认的单商品和强相关纯图名额。不改变候选的模型分数或原始文档。"""
    number = requested_number(question)
    if not number or not isinstance(names, (list, tuple)) or len(names) != 1:
        return selected
    local = [r["doc"] for r in ranked if r["doc"].get("source") == "local"]
    if (not local or any(d.get("item_name") != names[0] for d in local)
            or len({d.get("import_version") for d in local}) != 1
            or any(numbered_table(d["text"], number) for d in local)):
        return selected
    floor = max(policy.min_relevance, policy.local_primary_score)
    pictures = [r for r in selected if r["score"] >= floor and _picture(r["doc"])]
    if not pictures:
        return selected
    sections = {ctx._key(r["doc"]) for r in pictures}
    wanted = defaultdict(set)
    for doc in local:
        if not _picture(doc) or (key := ctx._key(doc)) not in sections:
            continue
        pos = doc["metadata"]["index"]
        wanted[key].update(i for i in (pos-1, pos+1) if i >= 0)
    for doc in local:
        if (key := ctx._key(doc)) in wanted:
            wanted[key].discard(doc["metadata"]["index"])
    wanted = {k: v for k, v in wanted.items() if v}
    if not wanted or sum(map(len, wanted.values())) > 20:
        return selected

    start = time.monotonic()
    logger.info("[numbered_table] 开始 | 纯图=%d | 章节=%d", len(pictures), len(wanted))
    try:
        seen = {d["pk"] for d in local}
        hits = [d for d in ctx._fetch(wanted)
                if (key := ctx._key(d)) in wanted and d["metadata"]["index"] in wanted[key]
                and d.get("source") == "local" and d["pk"] not in seen and d.get("source_chunk_id")
                and numbered_table(d["text"], number)]
        if len(hits) != 1:
            logger.info("[numbered_table] 无唯一表 | 候选=%d", len(hits))
            return selected
        candidate, = score(hits)
        if candidate["score"] < floor:
            logger.info("[numbered_table] 未达强证据线 | 保留原序")
            return selected
        remove = next(r for r in reversed(pictures) if ctx._key(r["doc"]) == ctx._key(hits[0]))
        # 用原约束、分差和上限重选。任何文字片或网页会被挤掉均回退。
        drop = remove["doc"]["evidence_id"]
        revised = [r for r in ranked if r["doc"]["evidence_id"] != drop] + [candidate]
        retained = choose(sorted(revised, key=lambda r: -r["score"]))
        expected = {r["doc"]["evidence_id"] for r in selected if r is not remove}
        expected.add(candidate["doc"]["evidence_id"])
        if (len(retained) != len(selected)
                or {r["doc"]["evidence_id"] for r in retained} != expected):
            logger.info("[numbered_table] 原筛选未通过或会影响其他证据 | 保留原序")
            return selected
        logger.info("[numbered_table] 替换纯图=1 | 输出=%d", len(retained))
        return retained
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        logger.warning("[numbered_table] 保留原结果 | 类型=%s | 位置=%s:%d",
                       type(exc).__name__, Path(frame.filename).name, frame.lineno)
        return selected
    finally:
        logger.info("[numbered_table] 完成 | 耗时=%.3fs", time.monotonic()-start)
