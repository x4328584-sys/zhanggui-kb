"""P29 表格阅读副本。按有明确合并关系的局部行组还原列号，不猜测缺失单元格。"""
from dataclasses import dataclass
from html.parser import HTMLParser
import re

from .manual_reading import _PICTURE
from workflow_logging import logger

_TABLE = re.compile(r"<table\b[^>]*>.*?</table\s*>", re.I|re.S)


@dataclass
class Cell:
    label: bool
    rows: int
    cols: int
    text: str = ""


class RowParser(HTMLParser):
    """容许大小写、属性顺序、引号变化、换行与省略尾标签。遇到嵌套表、图片或链接保留原表。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.cell = None
        self.in_row = False
        self.started = False
        self.closed = False
        self.script_tag = None
        self.in_head = False

    def handle_starttag(self, tag, attrs):
        if tag=="table":
            if self.started:
                raise ValueError("nested table")
            self.started=True
        elif tag=="thead":
            self.in_head=True
        elif tag=="tr":
            if len(self.rows)>=256 or (self.rows and not self.rows[-1]):
                raise ValueError("invalid row")
            self.rows.append([])
            self.in_row=True
            self.cell=None
        elif tag in ("td","th"):
            if not self.in_row or len(self.rows[-1])>=32:
                raise ValueError("invalid cell")
            spans={}
            for key,val in attrs:
                if key in ("rowspan","colspan"):
                    if key in spans or not re.fullmatch(r"[1-9][0-9]{0,2}", (val or "").strip()):
                        raise ValueError("invalid span")
                    spans[key]=int(val)
            self.cell=Cell(tag=="th" or self.in_head,spans.get("rowspan",1),spans.get("colspan",1))
            self.rows[-1].append(self.cell)
        elif tag=="br" and self.cell:
            self.cell.text+=" "
        elif tag in ("sup","sub") and self.cell and not self.script_tag:
            self.script_tag=tag
            self.cell.text+="^(" if tag=="sup" else "_("
        elif tag not in {"thead","tbody","tfoot","b","i","strong","em","span","p"}:
            raise ValueError("non-text cell")

    def handle_endtag(self, tag):
        if tag in ("sup","sub"):
            if self.script_tag!=tag or not self.cell:
                raise ValueError("unbalanced script")
            self.cell.text+=")"
            self.script_tag=None
        if tag=="thead":
            self.in_head=False
        if tag in ("tr","td","th","table"):
            if self.script_tag:
                raise ValueError("unclosed script")
            self.cell=None
        if tag in ("tr","table"):
            self.in_row=False
        if tag=="table":
            self.closed=True

    def handle_data(self, data):
        if self.cell:
            self.cell.text+=data
        elif data.strip():
            raise ValueError("unscoped text")


def _groups(rows):
    """跨行格在实际覆盖结束后释放，后续分区可有不同列数。整行保留源顺序。"""
    pending={}
    block=[]
    for index,row in enumerate(rows):
        if not row:
            raise ValueError("empty row")
        cells={col:c for col,(_,c) in pending.items()}
        pending={col:d for col,d in pending.items() if d[0]>index}
        col=0
        for entry in row:
            while col in cells:
                col+=1
            if col+entry.cols>32 or index+entry.rows>len(rows):
                raise ValueError("span outside table")
            for offset in range(entry.cols):
                k=col+offset
                if k in cells:
                    raise ValueError("span overlap")
                cells[k]=entry if offset==0 else None
                if entry.rows>1:
                    pending[k]=(index+entry.rows-1,cells[k])
            col+=entry.cols
        if max(cells)+1!=len(cells):
            raise ValueError("missing columns")
        block.append([cells[i] for i in range(len(cells))])
        if not pending:
            yield block
            block=[]


def _value(cell):
    return " ".join(cell.text.split()).replace("|","｜")


def _plain_header(row):
    """只接受有明确字段名的三列以上首行，避免把首行测量值当表头。"""
    if len(row)<3 or not all(c and c.cols==c.rows==1 for c in row):
        return False
    labels=[_value(c) for c in row]
    return (labels[0] in {"型号","机型","参数","项目","规格","属性","产品型号","选项","名称"}
            and len(set(labels))==len(row) and all(0<len(s)<=32 for s in labels)
            and not any(re.match(r"^[+≈~≤≥<>±-]?\s*\d",s) for s in labels[1:]))


def _view(match):
    """同宽局部行组复写跨行格，非矩形行组仅输出原行的字段。"""
    raw = match[0]
    try:
        parser=RowParser()
        parser.feed(raw)
        parser.close()
        if not parser.started or not parser.closed or not parser.rows:
            return raw
        lines=[]
        headers={}
        width=0
        first=True
        for group in _groups(parser.rows):
            uniform=all(len(row)==len(group[0]) for row in group)
            if len(group[0])!=width or not uniform:
                headers={}
            width=len(group[0])
            for row in group:
                if not uniform:
                    original=parser.rows[len(lines)]
                    fields=[_value(c) for c in original]
                    lines.append("原行 " + " | ".join(fields))
                    first=False
                    continue
                if width>1 and row[0].cols==width and row[0].rows==1:
                    lines.append("【分组："+_value(row[0])+"】")
                    first=True
                    continue
                is_header=all(not c or c.label for c in row) or (first and _plain_header(row))
                first=False
                if width==2 and not is_header and not headers and all(row):
                    lines.append(_value(row[0])+"："+_value(row[1]))
                    continue
                if is_header:
                    headers={i:_value(c) for i,c in enumerate(row)
                             if c and c.cols==1 and c.rows==1 and len(c.text.strip())<=32}
                fields=[]
                for i,c in enumerate(row):
                    if c is None:
                        continue
                    value=_value(c)
                    col=str(i+1) if c.cols==1 else f"{i+1}-{i+c.cols}"
                    key=(headers.get(i) if not is_header and c.cols==1 else None) or "列"+col
                    fields.append(key+"="+value)
                lines.append(" | ".join(fields))
        view="【表格，空格未给值】\n"+"\n".join(lines)+"\n【表格结束】"
        return view if len(view)<=len(raw) else raw
    except (ValueError,AssertionError):
        return raw


def table_reading(payload, docs):
    """保留每个 Prompt 原有数字标号、子题范围及截断标记。"""
    changed=0
    out=[]
    for row,doc in zip(payload["documents"],docs,strict=True):
        if doc["source_type"]=="milvus" and "<table" in doc["text"].lower():
            body=_PICTURE.sub(r"【图注 \1】",doc["text"])
            rendered = _TABLE.sub(_view,body)
            if rendered!=body:
                changed+=1
                row={**row,"text":rendered}
        out.append(row)
    logger.info("[answer_tables] 证据=%d | 还原表格片=%d",len(out),changed)
    return {**payload,"documents":out}
