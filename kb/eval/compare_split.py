"""离线比较两组 Markdown 切分边界对标注引文的影响。"""

import argparse
from bisect import bisect_right
import hashlib
import json
import logging
from pathlib import Path

from kb.import_process.node_document_split import SplitConfig, build_document_chunks, line_offsets
from workflow_logging import logger, log_step


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_EVIDENCE = Path(__file__).resolve().parent / "eval_doc" / "qa.evidence.json"


@log_step
def compare_split(evidence_path: Path = DEFAULT_EVIDENCE, *, root: Path = ROOT) -> dict:
    """按已标注的原文位置计算每个引文是否完整包含在单片中。"""
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    root = root.resolve()
    relative = Path(evidence["source_path"])
    if relative.is_absolute() or relative.drive or relative.root or ".." in relative.parts:
        raise ValueError("原文应为项目内的相对路径")
    source = (root / relative).resolve()
    if not source.is_relative_to(root):
        raise ValueError("原文不在项目目录中")
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != evidence["source_sha256"]:
        raise ValueError("原文摘要不匹配")
    markdown = raw.decode("utf-8-sig")
    offsets = line_offsets(markdown)
    spans = {}
    for case in evidence["cases"]:
        row = case["row"]
        if type(row) is not int or row < 1 or row in spans or not case["evidence"]:
            raise ValueError("题号重复或题目标注无效")
        spans[row] = []
        for ref in case["evidence"]:
            n, quote = ref["line"], ref["quote"]
            if type(n) is not int or not 1 <= n < len(offsets) or not isinstance(quote, str) or not quote:
                raise ValueError("行号或引文无效")
            line = markdown[offsets[n-1]:offsets[n]].rstrip("\r\n")
            i = line.find(quote)
            if i < 0 or line.find(quote, i+1) >= 0:
                raise ValueError("引文在所标行缺失或位置不唯一")
            start = offsets[n-1] + i
            spans[row].append((start, start + len(quote)))
    if not spans:
        raise ValueError("没有已标注的问题")
    total = sum(map(len, spans.values()))
    logger.info("原文摘要与标注已核对 | 题数=%d | 标注=%d", len(spans), total)
    results = []
    for max_chars, min_chars in ((1200, 200), (600, 120)):
        config = SplitConfig(max_chars=max_chars, min_chars=min_chars)
        logger.info("开始切分 | max_chars=%d | min_chars=%d", max_chars, min_chars)
        chunks, _, _ = build_document_chunks(markdown, source, evidence["item_name"], config)
        starts = [c["start_char"] for c in chunks]
        incomplete, retained = [], 0
        for row, refs in spans.items():
            count = sum(end <= chunks[bisect_right(starts, start)-1]["end_char"] for start, end in refs)
            retained += count
            if count < len(refs):
                incomplete.append(row)
        logger.info("切分对照完成 | 切片=%d | 完整引文=%d/%d | 完整题目=%d/%d",
                    len(chunks), retained, total, len(spans)-len(incomplete), len(spans))
        results.append({"max_chars": max_chars, "min_chars": min_chars, "chunks": len(chunks),
                        "retained_quotes": retained, "annotated_quotes": total,
                        "fully_retained_cases": len(spans)-len(incomplete), "total_cases": len(spans),
                        "incomplete_rows": incomplete})
    return {"metric": "single_chunk_quote_containment", "source_sha256": evidence["source_sha256"],
            "results": results}


def main() -> int:
    parser = argparse.ArgumentParser(description="仅验证标注位置的切分边界，无需检索或调用模型。")
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--output", type=Path, help="另存结果 JSON，目标文件须为新文件")
    args = parser.parse_args()
    logger.setLevel(logging.INFO)
    logger.addHandler(logging.StreamHandler())
    try:
        report = compare_split(args.evidence)
        payload = json.dumps(report, ensure_ascii=False, indent=2)
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8") as stream:
                stream.write(payload + "\n")
            logger.info("对照结果已保存 | 路径=%s", args.output)
        print(payload)
        return 0
    except Exception as exc:
        tb = exc.__traceback__
        while tb.tb_next:
            tb = tb.tb_next
        logger.error("切分对照失败 | 类型=%s | 位置=%s:%d", type(exc).__name__,
                     Path(tb.tb_frame.f_code.co_filename).name, tb.tb_lineno)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
