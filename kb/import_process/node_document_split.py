"""按 Markdown 标题、段落和完整句子切分；保留可核对的原文位置。"""

from bisect import bisect_right
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from markdown_it import MarkdownIt

from state import DocumentChunk, WorkflowState
from workflow_logging import logger, log_step


@dataclass(frozen=True)
class SplitConfig:
    max_chars: int = 1200
    min_chars: int = 200

    def __post_init__(self) -> None:
        """验证字符长度设置；这些是语义切分目标，不是强制截断上限。"""
        if (type(self.max_chars) is not int or type(self.min_chars) is not int
                or not 0 < self.min_chars <= self.max_chars):
            raise ValueError("切分长度必须为正整数，且 min_chars 不得大于 max_chars")


def line_offsets(markdown: str) -> list[int]:
    """将 Markdown 行号转换为原文字符位置，兼容 LF、CRLF 和 CR。"""
    offsets = [0] + [match.end() for match in re.finditer(r"\r\n|\r|\n", markdown)]
    if offsets[-1] != len(markdown):
        offsets.append(len(markdown))
    return offsets


def split_by_headers(markdown: str) -> list[dict]:
    """按真正的文档标题建立章节范围，保留前言和标题层级。"""
    parser = MarkdownIt("commonmark").enable("table")
    tokens = parser.parse(markdown)
    offsets = line_offsets(markdown)
    sections = []
    hierarchy = []
    start = 0
    for index, token in enumerate(tokens):
        if token.type != "heading_open" or token.level != 0 or token.map is None:
            continue
        position = offsets[token.map[0]]
        if position > start and markdown[start:position].strip():
            sections.append({"start": start, "end": position, "heading_path": list(hierarchy)})
            start = position
        level = int(token.tag[1:])
        inline = tokens[index + 1]
        title = parser.renderer.renderInlineAsText(inline.children or [], parser.options, {}).strip()
        hierarchy = [item for item in hierarchy if item["level"] < level]
        hierarchy.append({"level": level, "title": title or "未命名标题"})
    if start < len(markdown):
        sections.append({"start": start, "end": len(markdown), "heading_path": list(hierarchy)})
    if not hierarchy:
        logger.info("[split_by_headers] 无标题兜底：保留全文，后续按段落和句子细分")
    logger.info("[split_by_headers] 标题切分完成 | 章节数=%d | 无标题章节数=%d",
                len(sections), sum(not section["heading_path"] for section in sections))
    return sections


def collect_markdown_blocks(markdown: str) -> list[dict]:
    """获取原文块范围，保护表格、代码、图片、链接及完整列表项。"""
    parser = MarkdownIt("commonmark").enable("table")
    tokens = parser.parse(markdown)
    offsets = line_offsets(markdown)
    blocks = []
    top_list = False
    for index, token in enumerate(tokens):
        if token.level == 0 and token.type in {"bullet_list_open", "ordered_list_open"}:
            top_list = True
            continue
        if token.level == 0 and token.type in {"bullet_list_close", "ordered_list_close"}:
            top_list = False
            continue
        is_item = top_list and token.type == "list_item_open" and token.level == 1
        if token.map is None or token.nesting == -1 or (token.level != 0 and not is_item):
            continue
        start, end = (offsets[line] for line in token.map)
        kind = "list_item" if is_item else token.type
        protected = kind != "paragraph_open"
        if not protected and index + 1 < len(tokens):
            children = tokens[index + 1].children or []
            protected = any(child.type in {"image", "link_open", "code_inline", "html_inline"} for child in children)
            if protected:
                kind = "paragraph_with_inline_structure"
        blocks.append({"start": start, "end": end, "protected": protected, "kind": kind})
    return blocks


def split_long_paragraph(markdown: str, start: int, end: int, max_chars: int) -> list[dict]:
    """超长普通段落先换行，再按完整句子分开，绝不按字符硬切。"""
    boundaries = [start]
    # 换行优先；完整句子终止符保留在前一单元中。
    for line in re.finditer(r".*?(?:\r\n|\r|\n|$)", markdown[start:end]):
        if line.start() == line.end():
            continue
        line_start, line_end = start + line.start(), start + line.end()
        text = markdown[line_start:line_end]
        if len(text) > max_chars:
            sentence_pattern = r'''(?:[。！？；]+|[.!?;]+(?=[\s"'”’」』]|$))["'”’」』]*[ \t]*'''
            for match in re.finditer(sentence_pattern, text):
                position = line_start + match.end()
                if position > boundaries[-1]:
                    boundaries.append(position)
        if line_end > boundaries[-1]:
            boundaries.append(line_end)
    if boundaries[-1] != end:
        boundaries.append(end)
    units = [{"start": left, "end": right, "kind": "sentence_or_line"}
             for left, right in zip(boundaries, boundaries[1:]) if left < right]
    # 不能产生只有空白的切片，将空白吸收到相邻单元。
    merged = []
    for unit in units:
        if merged and not markdown[unit["start"]:unit["end"]].strip():
            merged[-1]["end"] = unit["end"]
        else:
            merged.append(unit)
    if len(merged) > 1 and not markdown[merged[0]["start"]:merged[0]["end"]].strip():
        merged[1]["start"] = merged[0]["start"]
        merged.pop(0)
    return merged


def section_units(markdown: str, section: dict, blocks: list[dict], max_chars: int) -> list[dict]:
    """构造章节内完整单元，保留块间空白和引用定义。"""
    units = []
    cursor = section["start"]
    for block in blocks:
        if block["start"] < section["start"] or block["end"] > section["end"]:
            continue
        start = block["start"]
        if cursor < start:
            gap = markdown[cursor:start]
            if gap.strip():
                units.append({"start": cursor, "end": start, "kind": "reference_or_other"})
            else:
                start = cursor
        end = block["end"]
        if not block["protected"] and end - start > max_chars:
            units.extend(split_long_paragraph(markdown, start, end, max_chars))
        else:
            units.append({"start": start, "end": end, "kind": block["kind"]})
        cursor = end
    if cursor < section["end"]:
        if units and not markdown[cursor:section["end"]].strip():
            units[-1]["end"] = section["end"]
        else:
            units.append({"start": cursor, "end": section["end"], "kind": "reference_or_other"})
    return units


def pack_section_units(units: list[dict], settings: SplitConfig) -> list[list[dict]]:
    """同一标题内合并相邻单元，并在不截句的前提下平衡过短尾片。"""
    groups: list[list[dict]] = []
    for unit in units:
        if groups and unit["end"] - groups[-1][0]["start"] <= settings.max_chars:
            groups[-1].append(unit)
        else:
            groups.append([unit])
    if len(groups) >= 2:
        previous, tail = groups[-2:]
        while (tail[-1]["end"] - tail[0]["start"] < settings.min_chars and len(previous) > 1):
            move = previous[-1]
            if (tail[-1]["end"] - move["start"] > settings.max_chars
                    or move["start"] - previous[0]["start"] < settings.min_chars):
                break
            tail.insert(0, previous.pop())
    return groups


def build_document_chunks(markdown: str, source_path: Path, file_title: str,
                          settings: SplitConfig) -> tuple[list[DocumentChunk], dict, list[str]]:
    """生成带标题、位置、稳定标识的切片，并核对原文覆盖与统计。"""
    sections = split_by_headers(markdown)
    blocks = collect_markdown_blocks(markdown)
    offsets = line_offsets(markdown)
    chunks: list[DocumentChunk] = []
    warnings = []
    for section_index, section in enumerate(sections):
        units = section_units(markdown, section, blocks, settings.max_chars)
        groups = pack_section_units(units, settings)
        logger.debug("[build_document_chunks] 章节=%d | 标题层数=%d | 单元数=%d | 合并后切片数=%d",
                     section_index + 1, len(section["heading_path"]), len(units), len(groups))
        for group in groups:
            start, end = group[0]["start"], group[-1]["end"]
            content = markdown[start:end]
            heading_path = section["heading_path"]
            oversized = len(content) > settings.max_chars
            chunk_id = hashlib.sha256(
                f"{source_path}\0{start}\0{end}\0{content}".encode("utf-8")
            ).hexdigest()[:24]
            chunks.append({
                "chunk_id": chunk_id, "index": len(chunks), "content": content,
                "file_title": file_title,
                "parent_title": heading_path[-2]["title"] if len(heading_path) > 1 else file_title,
                "section_title": heading_path[-1]["title"] if heading_path else file_title,
                "heading_path": [dict(item) for item in heading_path],
                "source_path": str(source_path), "section_index": section_index,
                "start_char": start, "end_char": end,
                "start_line": bisect_right(offsets, start),
                "end_line": bisect_right(offsets, max(start, end - 1)),
                "char_count": len(content), "oversized": oversized,
            })
            if oversized:
                warnings.append(f"切片 {len(chunks)} 为 {len(content)} 字符；为保留完整句子或 Markdown 结构，未强制截断")
    if not chunks or "".join(chunk["content"] for chunk in chunks) != markdown:
        raise RuntimeError("切分结果未完整覆盖原文，未保存切片")
    logger.info("[build_document_chunks] 原文完整覆盖检查通过 | 切片数=%d", len(chunks))
    sizes = [chunk["char_count"] for chunk in chunks]
    short_count = sum(size < settings.min_chars for size in sizes)
    if short_count:
        warnings.append(f"{short_count} 个片段短于目标最小长度；保留标题边界，不跨章节强行合并")
    stats = {
        "total_chunks": len(chunks), "heading_sections": len(sections),
        "total_chars": sum(sizes), "min_chars": min(sizes), "max_chars": max(sizes),
        "average_chars": round(sum(sizes) / len(sizes), 2),
        "oversized_chunks": sum(chunk["oversized"] for chunk in chunks), "short_chunks": short_count,
    }
    return chunks, stats, warnings


def save_chunk_backup(payload: dict, output_dir: str | Path) -> Path:
    """在独立运行目录原子保存 JSON，避免覆盖旧结果或写出半成品。"""
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="split_", dir=root))
    destination = run_dir / "chunks.json"
    temporary = run_dir / "chunks.json.part"
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("[save_chunk_backup] JSON 备份完成 | 路径=%s", destination)
    return destination


@log_step
def node_document_split(state: WorkflowState, *, settings: SplitConfig | None = None,
                        output_dir: str | Path = "outputs") -> dict[str, object]:
    """切分节点：读取共享状态、生成切片和统计、保存 JSON，返回字段更新。"""
    settings = settings or SplitConfig()
    markdown = state.get("markdown")
    if not isinstance(markdown, str) or not markdown.strip():
        raise ValueError("文档切分节点需要非空 markdown 正文")
    raw_source = state.get("source_path")
    if not isinstance(raw_source, (str, Path)) or not str(raw_source).strip():
        raise ValueError("文档切分节点需要 source_path")
    source = Path(raw_source).expanduser().resolve()
    supplied_title = state.get("file_title")
    if supplied_title is not None and (not isinstance(supplied_title, str) or not supplied_title.strip()):
        raise ValueError("file_title 必须是非空文本")
    file_title = supplied_title.strip() if supplied_title else source.stem
    logger.info("[node_document_split] 输入就绪 | 字符数=%d | 目标长度=%d~%d | 标题来源=%s",
                len(markdown), settings.min_chars, settings.max_chars, "传入标题" if supplied_title else "文件名")
    chunks, stats, warnings = build_document_chunks(markdown, source, file_title, settings)
    payload = {
        "schema_version": 1, "source_path": str(source),
        "markdown_path": str(state.get("markdown_path", "")),
        "file_title": file_title, "settings": asdict(settings),
        "statistics": stats, "warnings": warnings, "chunks": chunks,
    }
    json_path = save_chunk_backup(payload, output_dir)
    logger.info("[node_document_split] 切分统计 | 切片=%d | 字符=%d | 最短=%d | 最长=%d | 超长=%d | 过短=%d",
                stats["total_chunks"], stats["total_chars"], stats["min_chars"], stats["max_chars"],
                stats["oversized_chunks"], stats["short_chunks"])
    for warning in warnings:
        logger.warning("[node_document_split] %s", warning)
    return {"file_title": file_title, "chunks": chunks, "chunk_json_path": json_path,
            "split_stats": stats, "split_warnings": warnings}
