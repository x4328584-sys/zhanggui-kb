"""Static diagnostics. No inference, network or file I/O."""
from collections import Counter
from html import unescape
import re
import unicodedata

from markdown_it import MarkdownIt

from .catalog import source_key

MD = MarkdownIt("commonmark").enable("table")
TABLE = re.compile(r"<table\b[^>]*>.*?</table\s*>", re.I | re.S)
PART = re.compile(r"</?(?:table|thead|tbody|tr|t[hd])\b", re.I)
ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr\s*>", re.I | re.S)
IMAGE = re.compile(r"!\[(?P<alt>(?:(?!\]\(|!\[)[^\n])*)\]\((?:[^()\n]|\([^()\n]*\))*\)|<img\b[^>]*>", re.I)
STEP = re.compile(r"^\s*(?:[-*+>]\s+)?(?:\*\*)?(?:"
                  r"步骤\s*(?P<label>\d{1,2})(?!\d)|第\s*(?P<ord>\d{1,2})\s*步|"
                  r"\((?P<bracket>\d{1,2})\)|(?P<num>\d{1,2})[.、)](?!\d)|"
                  r"(?P<bare>\d{1,2})\s+(?=[\u4e00-\u9fff]))")
QUERY = "这台设备第一次开机需要做什么？"


def heading(c):
    return [h["title"].strip() for h in (c.get("heading_path") or []) if h["title"].strip()]


def adjacent(a, b, *, same_section=True):
    return bool(a and b and source_key(a) == source_key(b) and a["index"]+1 == b["index"]
                and (not same_section or (a["section_index"] is not None and
                     a["section_index"] == b["section_index"])))


def readable(t):
    t = IMAGE.sub("", t)
    t = re.sub(r"<[^>]+>|https?://\S+|\]\([^)]+\)", "", t)
    return re.sub(r"[\W_]+", "", unescape(t))


def structure(t):
    md = [token.map for token in MD.parse(t) if token.type == "table_open"] if "|" in t else []
    rows = ROW.findall(t)
    cols = [len(re.findall("<t[hd]" + r"\b", row, re.I)) for row in rows]
    frag = bool(PART.search(TABLE.sub("", t)))
    sample = IMAGE.sub("", t)
    if md:
        lines = t.splitlines()
        for start, end in md:
            lines[start:end] = [""] * (end-start)
        sample = IMAGE.sub("", "\n".join(lines))
    if PART.search(sample):
        sample = "\n".join(ln for ln in TABLE.sub("", sample).splitlines() if not PART.search(ln))
    steps = []
    for line in unicodedata.normalize("NFKC", sample).splitlines():
        if match := STEP.match(line):
            if int(match[match.lastgroup]) > 0:
                steps.append((match.lastgroup, int(match[match.lastgroup])))
    tables = TABLE.findall(t) + ["\n".join(t.splitlines()[start:end]) for start, end in md]
    return dict(tables=tables, markdown=len(md), html_opens=len(re.findall(r"<table\b", t, re.I)),
                html_tags=bool(PART.search(t)), fragment=frag, rows=len(rows),
                first_cols=cols[0] if cols else 0, last_cols=cols[-1] if cols else 0,
                no_th=bool(PART.search(t) and not re.search(r"<th\b", t, re.I)), steps=steps)


def pictures(t, before="", after=""):
    hits = list(IMAGE.finditer(t))
    only = bool(hits and not readable(t))
    isolated = captioned = weak_local = 0
    for pos, match in enumerate(hits):
        alt = match["alt"] or ""
        if not alt and (attr := re.search(r"""\balt\s*=\s*['"]([^'"]*)""", match[0], re.I)):
            alt = attr[1]
        left = t[hits[pos-1].end() if pos else 0:match.start()]
        right = t[match.end():hits[pos+1].start() if pos+1<len(hits) else len(t)]
        if not pos and before:
            previous_images = list(IMAGE.finditer(before))
            left = before[previous_images[-1].end() if previous_images else 0:] + left
        if pos+1 == len(hits) and after:
            next_image = IMAGE.search(after)
            right += after[:next_image.start() if next_image else None]
        weak = max(len(readable(left[-160:])), len(readable(right[:160]))) < 12
        caption = len(readable(alt)) >= 4
        weak_local += weak
        captioned += caption
        isolated += int(not caption and weak)
    return dict(images=len(hits), image_only=only, weak_local=weak_local,
                captioned=captioned, isolated=isolated)


def analyze(cs, bge, rerank, bge_max, rerank_max):
    sections = Counter((source_key(c), c["section_index"]) for c in cs)
    seen = Counter()
    features = [structure(c["content"]) for c in cs]
    result = []
    for j in range(0, len(cs), 96):
        batch = cs[j:j+96]
        dense = bge.encode_batch([c["item_name"]+"\n"+c["content"] for c in batch])
        pairs = rerank.encode_batch([(QUERY, (c["file_title"].strip()+"\n"+c["content"].strip()).strip())
                                     for c in batch])
        for i, (c, vec, pair) in enumerate(zip(batch, dense, pairs, strict=True), j):
            p = cs[i-1] if i else None
            n = cs[i+1] if i+1 < len(cs) else None
            t, h = c["content"], heading(c)
            k = (source_key(c), c["section_index"])
            first = not seen[k]
            seen[k] += 1
            f = features[i]
            tables = f.pop("tables")
            table_lengths = [len(rerank.encode(QUERY, (c["file_title"].strip()+"\n"+table).strip()).ids)
                             for table in tables]
            a = adjacent(p, c)
            prev = features[i-1] if adjacent(p, c, same_section=False) else {}
            left, right = prev.get("steps"), f["steps"]
            toc = bool(h and re.sub(r"\s+", "", h[-1]).strip("#") in ("目录", "索引", "插图目录", "表格目录"))
            crosses = bool(not toc and left and right and left[-1][0] == right[0][0]
                           and left[-1][1]+1 == right[0][1])
            repair = bool(a and c.get("parent_source_chunk_id") and
                          c["parent_source_chunk_id"] == p.get("parent_source_chunk_id")
                          and c["repair_part_index"] == p["repair_part_index"]+1)
            possible = bool(a and not repair and f["first_cols"] >= 2 and
                            prev["last_cols"] == f["first_cols"] and f["no_th"] and
                            re.search(r"</table>\s*$", p["content"], re.I) and
                            re.match(r"\s*(?:续表\s*)?<table\b", t, re.I))
            pics = pictures(t, p["content"] if a else "", n["content"] if adjacent(c, n) else "")
            row = dict(item=c["item_name"], version=c["import_version"], document=c["item_document_id"],
                       source_file=source_key(c)[-1], idx=c["index"], section=c["section_index"],
                       chunk=c["source_chunk_id"], chars=len(t), oversized=bool(c["oversized"]),
                       bge_tokens=len(vec.ids), pair_tokens=len(pair.ids),
                       bge_over=len(vec.ids)>bge_max, pair_over=len(pair.ids)>rerank_max,
                       **{key: val for key, val in f.items() if key != "steps"},
                       complete_tables=len(tables), table_over=sum(length>rerank_max for length in table_lengths),
                       max_table_tokens=max(table_lengths, default=0),
                       repair_part=c["repair_part_index"] or 0, repair_join=repair, possible_join=possible,
                       depth=len(h), section_size=sections[k], ordinal=seen[k],
                       missing_leaf=bool(not first and h and h[-1] not in t),
                       prev_idx=p["index"] if prev else "", step_edge=crosses, same_section=a,
                       step_from=left[-1][1] if crosses else "", step_to=right[0][1] if crosses else "",
                       step_type=right[0][0] if crosses else "", **pics)
            result.append(row)
    return result
