"""真实 Markdown 和 LangGraph 的文档切分检查，不调用外部模型。"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from image_processing import ImageConfig
from kb.import_process.node_document_split import (
    SplitConfig, build_document_chunks, node_document_split, pack_section_units, split_by_headers,
)
from workflow import build_workflow

check = TestCase()
passed = []
with tempfile.TemporaryDirectory(prefix="zhanggui_split_tests_") as temporary:
    root = Path(temporary)
    source = root / "门店说明.md"
    text = ("前言。\r\n\r\n# 系统\r\n简介。\r\n\r\n## 网络\r\n网络设置。\r\n"
            "#### 参数\r\n端口 9000。\r\n\r\n## 设备\r\n设备设置。\r\n"
            "\r\n```python\r\n# 不是真标题\r\nprint('ok')\r\n```\r\n")
    source.write_bytes(text.encode("utf-8"))
    sections = split_by_headers(text)
    check.assertEqual([s["heading_path"][-1]["title"] if s["heading_path"] else "" for s in sections],
                      ["", "系统", "网络", "参数", "设备"])
    check.assertEqual([item["level"] for item in sections[3]["heading_path"]], [1, 2, 4])
    settings = SplitConfig(max_chars=100, min_chars=10)
    chunks, stats, warnings = build_document_chunks(text, source, "文件标题", settings)
    check.assertEqual("".join(c["content"] for c in chunks), text)
    check.assertEqual(stats["total_chars"], len(text))
    parameters = next(c for c in chunks if c["section_title"] == "参数")
    check.assertEqual(parameters["parent_title"], "网络")
    check.assertEqual(parameters["file_title"], "文件标题")
    for chunk in chunks:
        check.assertEqual(text[chunk["start_char"]:chunk["end_char"]], chunk["content"])
        check.assertGreaterEqual(chunk["start_line"], 1)
    again, _, _ = build_document_chunks(text, source, "文件标题", settings)
    check.assertEqual([c["chunk_id"] for c in again], [c["chunk_id"] for c in chunks])
    leading = "\r\n\r\n# 标题\r\n正文。\r\n"
    leading_chunks, _, _ = build_document_chunks(leading, source, "标题", settings)
    check.assertEqual("".join(c["content"] for c in leading_chunks), leading)
    check.assertTrue(all(c["content"].strip() for c in leading_chunks))
    passed.append("标题层级/跳级/前言/CRLF/代码伪标题/父标题/稳定ID/原文完整覆盖")

    setext = "总标题\n======\n正文。\n\n子标题\n------\n内容。\n"
    check.assertEqual([s["heading_path"][-1]["title"] for s in split_by_headers(setext)], ["总标题", "子标题"])
    quoted = "# 正文\n\n> ## 引用内标题\n> 引用内容\n\n结束。\n"
    check.assertEqual(len(split_by_headers(quoted)), 1)
    plain = ("这是第一句话。第二句话包含数字 3.14。This is a complete sentence. 下一句内容。" * 12) + "\n"
    plain_chunks, _, _ = build_document_chunks(plain, source, "纯文本", SplitConfig(100, 20))
    check.assertGreater(len(plain_chunks), 1)
    check.assertEqual("".join(c["content"] for c in plain_chunks), plain)
    check.assertTrue(all(c["char_count"] <= 100 for c in plain_chunks))
    check.assertTrue(all(c["heading_path"] == [] for c in plain_chunks))
    for chunk in plain_chunks[:-1]:
        check.assertTrue(chunk["content"].rstrip().endswith(("。", ".", "!", "?", ";")))
    passed.append("Setext标题/引用块标题不升格/无标题兜底/中英文句子完整切分")

    units = [{"start": 0, "end": 30}, {"start": 30, "end": 60}, {"start": 60, "end": 85}]
    packed = pack_section_units(units, SplitConfig(60, 30))
    check.assertEqual([g[-1]["end"] - g[0]["start"] for g in packed], [30, 55])
    distinct = "# A\n短文。\n# B\n另一短文。\n"
    distinct_chunks, _, _ = build_document_chunks(distinct, source, "标题", SplitConfig(100, 30))
    check.assertEqual(len(distinct_chunks), 2)
    check.assertEqual([c["section_title"] for c in distinct_chunks], ["A", "B"])
    sentence = "长" * 300
    long_chunks, long_stats, long_warnings = build_document_chunks(sentence, source, "长句", SplitConfig(100, 20))
    check.assertEqual(len(long_chunks), 1)
    check.assertTrue(long_chunks[0]["oversized"])
    check.assertEqual(long_stats["oversized_chunks"], 1)
    check.assertTrue(long_warnings)
    passed.append("同标题短尾片平衡，不跨章节拼接，不硬切超长句子并标记警告")

    table = "| 字段 | 值 |\n| --- | --- |\n" + "| IP | 192.168.0.1 |\n" * 12
    code = "```python\n" + "print('a.b')\n" * 12 + "```\n"
    image = "![这是一张图。摘要含句号。](https://storage.example/image?signature=" + "a" * 180 + ")\n"
    structured = "# 结构\n\n" + table + "\n" + code + "\n" + image
    structure_chunks, _, _ = build_document_chunks(structured, source, "结构", SplitConfig(100, 20))
    check.assertEqual("".join(c["content"] for c in structure_chunks), structured)
    for block in (table, code, image):
        check.assertTrue(any(block in chunk["content"] for chunk in structure_chunks))
    list_text = "# 列表\n\n" + "".join(f"{i}. 完整步骤 {i}，操作说明。\n" for i in range(1, 30))
    list_chunks, _, _ = build_document_chunks(list_text, source, "列表", SplitConfig(100, 20))
    check.assertEqual("".join(c["content"] for c in list_chunks), list_text)
    check.assertTrue(all(c["char_count"] <= 100 for c in list_chunks))
    passed.append("表格/围栏代码/图片摘要与签名链接保持完整，长列表按完整项目切分")

    state = {"source_path": source, "markdown_path": source, "markdown": text, "file_title": "用户标题",
             "image_results": [{"summary": "原有图片结果"}]}
    before = dict(state)
    result = node_document_split(state, settings=settings, output_dir=root / "out")
    check.assertEqual(state, before)
    check.assertEqual(result["file_title"], "用户标题")
    stored = json.loads(result["chunk_json_path"].read_text(encoding="utf-8"))
    check.assertEqual(stored["chunks"], result["chunks"])
    check.assertEqual(stored["statistics"], result["split_stats"])
    check.assertEqual(stored["settings"], {"max_chars": 100, "min_chars": 10})
    second = node_document_split(state, settings=settings, output_dir=root / "out")
    check.assertNotEqual(result["chunk_json_path"], second["chunk_json_path"])
    check.assertEqual(result["chunks"], second["chunks"])
    with patch("kb.import_process.node_document_split.save_chunk_backup", side_effect=OSError("disk full")):
        with check.assertRaises(OSError):
            node_document_split(state, output_dir=root / "out")
    check.assertEqual(state, before)
    for bad in [SplitConfig]:
        for maximum, minimum in [(0, 1), (100, 101), (True, 1), (100.5, 2)]:
            with check.assertRaises(ValueError):
                bad(maximum, minimum)
    for invalid in [{}, {"source_path": source, "markdown": " "}, {**state, "file_title": ""}]:
        with check.assertRaises(ValueError):
            node_document_split(invalid, output_dir=root / "out")
    passed.append("状态只返回更新/文件标题/独立JSON备份/写盘失败不更新状态/无效配置拒绝")

    graph = build_workflow(root / "graph-out", split_config=settings)
    events = list(graph.stream({"source_path": source}, stream_mode="updates"))
    check.assertEqual([key for event in events for key in event], ["dispatch_task", "read_markdown", "node_document_split"])
    final = graph.invoke({"source_path": source})
    check.assertEqual(final["markdown"], text)
    check.assertEqual(final["file_type"], "markdown")
    check.assertEqual(final["file_title"], source.stem)
    pdf = root / "手册.pdf"
    pdf.write_bytes(b"%PDF-1.7\nfixture")
    with patch("mineru_api.parse_remote_pdf", return_value=source):
        pdf_graph = build_workflow(root / "graph-pdf", api_url="http://mineru.example", split_config=settings)
        pdf_events = list(pdf_graph.stream({"source_path": pdf}, stream_mode="updates"))
    check.assertEqual([key for event in pdf_events for key in event], ["dispatch_task", "parse_pdf", "node_document_split"])
    check.assertEqual(pdf_events[-1]["node_document_split"]["file_title"], "手册")
    passed.append("真实LangGraph的Markdown/PDF两分支均接入切分，保留原来源与正文")

    image_config = ImageConfig(vl_base_url="https://test.invalid", vl_api_key="test", vl_model="test",
                               minio_endpoint="https://test.invalid", minio_access_key="test",
                               minio_secret_key="test", minio_bucket="test", minio_public_base_url="https://test.invalid")
    with patch("image_processing.requests.Session") as http, patch("image_processing.Minio") as storage:
        image_graph = build_workflow(root / "full-out", image_config=image_config, split_config=settings)
        full_events = list(image_graph.stream({"source_path": source}, stream_mode="updates"))
    check.assertEqual([key for event in full_events for key in event],
                      ["dispatch_task", "read_markdown", "process_images", "node_document_split"])
    http.assert_not_called()
    storage.assert_not_called()
    passed.append("图片节点之后连接切分节点，无图片时整图不调用外部服务")

    command = [sys.executable, str(Path(__file__).resolve().parents[1] / "main.py"), str(source),
               "--split-document", "--file-title", "命令行标题", "--output-dir", str(root / "cli-out")]
    completed = subprocess.run(command, capture_output=True)
    check.assertEqual(completed.returncode, 0, completed.stderr)
    cli_json = next((root / "cli-out").glob("split_*/chunks.json"))
    check.assertEqual(json.loads(cli_json.read_text(encoding="utf-8"))["file_title"], "命令行标题")
    bad = subprocess.run(command + ["--chunk-size", "10", "--chunk-min-size", "20"], capture_output=True)
    check.assertEqual(bad.returncode, 1)
    passed.append("真实CLI生成切片JSON并使用指定标题，无效长度设置友好失败")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组文档切分检查。")
