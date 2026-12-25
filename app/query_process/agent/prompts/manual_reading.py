"""P28 只处理模型阅读副本。原始证据、上下文顺序和图片展示保持独立。"""
from collections import defaultdict
import re

from app.query_process.manual_context import _join, _key
from workflow_logging import logger


# 仅处理单行行内图片，保留全部替代文本。普通链接、带标题或嵌套链接原样传递。
_PICTURE = re.compile(
    r"!\[([^\[\]\n]*)\]\(<?https?://[^()<>\s?#]+\.(?:jpe?g|png|webp|gif|bmp|svg)"
    r"(?:[?#][^()<>\s]*)?>?\)", re.I)
_TABLE = re.compile(r"<table>(.*?)</table>", re.I | re.S)
_ROW = re.compile(r"\s*<tr>(.*?)</tr>", re.I | re.S)
_CELL = re.compile(r'\s*<(td|th)((?: (?:rowspan|colspan)="[1-9]\d{0,2}")*)>'
                   r'([^<|\r\n]*)</\1>', re.I)
_SPAN = re.compile(r'(rowspan|colspan)="(\d+)"')


def _read_table(match):
    """仅还原矩形、无嵌套的整表。保持合并格的原始文字，拒绝猜测空格含义。"""
    raw, body = match[0], match[1].strip()
    if body.lower().startswith("<tbody>") and body.lower().endswith("</tbody>"):
        body = body[7:-8].strip()
    rows, pending = [], {}
    pos = width = 0
    while pos < len(body):
        row = _ROW.match(body, pos)
        if not row or len(rows) >= 256:
            return raw
        pos = row.end()
        # pending 的值为 (已占用至第几行, 原文)。跨列只显示一次。
        used = {col:text for col, (_, text) in pending.items()}
        pending = {col:data for col,data in pending.items() if data[0] > len(rows)}
        cells = row[1].strip()
        index = col = 0
        while index < len(cells):
            cell = _CELL.match(cells, index)
            if not cell:
                return raw
            index = cell.end()
            attrs = _SPAN.findall(cell[2].lower())
            spans = dict(attrs)
            if len(spans) != len(attrs):
                return raw
            height = int(spans.get("rowspan",1))
            size = int(spans.get("colspan",1))
            while col in used:
                col += 1
            if col + size > 32 or height > 256:
                return raw
            for i in range(col,col+size):
                if i in used:
                    return raw
                used[i] = cell[3] if i==col else ""
                if height>1:
                    pending[i] = len(rows)+height-1, used[i]
            col += size
        width = width or len(used)
        if not width or len(used)!=width or max(used)!=width-1:
            return raw
        rows.append(" | ".join(used[i] for i in range(width)))
    if pending or not rows:
        return raw
    view = "【表格】\n" + "\n".join(rows) + "\n【表格结束】"
    return view if len(view)<=len(raw) else raw


def reading_sequences(docs):
    """返回同型号、版本、文件、章节和子题内可接续的原角标，不按分值重排证据。"""
    sections = defaultdict(lambda: defaultdict(list))
    for i, doc in enumerate(docs,1):
        key = _key(doc)
        if key and not doc.get("context_truncated"):
            scope = tuple(sorted(doc.get("covered_subquery_ids",[])))
            sections[key,scope][doc["metadata"]["index"]].append(i)
    sequences = []
    for section in sections.values():
        previous, chain = None, []
        for index, ids in sorted(section.items()):
            if len(ids)!=1:
                continue
            number = ids[0]
            if (previous is not None and index==previous+1
                    and _join(docs[chain[-1]-1],docs[number-1])):
                chain.append(number)
                if len(chain)==2:
                    sequences.append(chain)
            else:
                chain = [number]
            previous = index
    return [[f"[{n}]" for n in seq] for seq in sequences]


def manual_reading(payload, docs):
    """构建模型阅读视图。编号、来源、正文预算及子题许可范围以原始副本为准。"""
    sequences = reading_sequences(docs)
    images = tables = 0
    documents = []
    for row, doc in zip(payload["documents"], docs, strict=True):
        if doc["source_type"]!="milvus":
            documents.append(row)
            continue
        body, count = _PICTURE.subn(r"【图注 \1】", row["text"])
        images += count
        formatted = _TABLE.sub(_read_table, body)
        tables += int(formatted!=body)
        documents.append({**row,"text":formatted,"context_truncated":bool(doc.get("context_truncated"))})
    logger.info("[manual_reading] 文档数=%d | 连续段组=%d | 图片地址省略=%d | 表格重排片=%d",
                len(documents),len(sequences),images,tables)
    return {**payload,"documents":documents,"reading_sequences":sequences}
