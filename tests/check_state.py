"""使用真实 LangGraph 检查条件分流、字段合并、错误停止和调用隔离。"""

from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langgraph.graph.state import CompiledStateGraph
from nodes import dispatch_task, parse_pdf, read_markdown
from state import WorkflowState
from workflow import build_workflow, route_document, run_initial_nodes

check = TestCase()
passed = []
with tempfile.TemporaryDirectory(prefix="zhanggui_graph_tests_") as temporary:
    root = Path(temporary)
    markdown_path = root / "原文.md"
    markdown_path.write_text("# 门店制度", encoding="utf-8")
    pdf_path = root / "原始.pdf"
    pdf_path.write_bytes(b"%PDF-1.7 sample")
    exported = root / "converted.md"
    exported.write_text("# PDF 解析内容", encoding="utf-8")

    initial = WorkflowState(source_path=str(markdown_path))
    before = dict(initial)
    update = dispatch_task(initial)
    check.assertEqual(initial, before)
    check.assertEqual(set(update), {"source_path", "file_type", "task_id"})
    snapshot = {**initial, **update}
    before = dict(snapshot)
    update = read_markdown(snapshot)
    check.assertEqual(snapshot, before)
    check.assertEqual(set(update), {"markdown", "markdown_path", "asset_base_dir"})
    passed.append("节点返回局部更新，不原地修改输入")

    graph = build_workflow(api_url="http://mineru.example:8000")
    check.assertIsInstance(graph, CompiledStateGraph)
    with patch("mineru_api.parse_remote_pdf") as remote:
        events = list(graph.stream(initial, stream_mode="updates"))
        result = graph.invoke(initial)
    remote.assert_not_called()
    check.assertEqual([key for event in events for key in event], ["dispatch_task", "read_markdown"])
    check.assertEqual(result["source_path"], markdown_path)
    check.assertEqual(result["file_type"], "markdown")
    check.assertEqual(result["markdown"], "# 门店制度")
    check.assertEqual(initial, {"source_path": str(markdown_path)})
    passed.append("真实编译图：Markdown 只进入读取分支，字段合并且输入不变")

    pdf_input = WorkflowState(source_path=str(pdf_path))
    with patch("mineru_api.parse_remote_pdf", return_value=exported) as remote:
        events = list(graph.stream(pdf_input, stream_mode="updates"))
        result = graph.invoke(pdf_input)
    check.assertEqual([key for event in events for key in event], ["dispatch_task", "parse_pdf"])
    check.assertEqual(result["source_path"], pdf_path)
    check.assertEqual(result["file_type"], "pdf")
    check.assertEqual(result["markdown_path"], exported)
    check.assertEqual(result["markdown"], "# PDF 解析内容")
    check.assertEqual(remote.call_args.kwargs["tier"], "basic")
    check.assertNotIn("api_key", result)
    check.assertEqual(pdf_input, {"source_path": str(pdf_path)})
    passed.append("真实编译图：PDF 只进入解析分支，保留原始来源与 Basic 配置")

    local_run = root / "local-run"
    local_run.mkdir()
    (local_run / "document.md").write_text("# 本地解析", encoding="utf-8")
    with patch("nodes.shutil.which", return_value="mock-mineru-kit"), patch(
        "nodes.tempfile.mkdtemp", return_value=str(local_run)
    ), patch("nodes.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
        result = run_initial_nodes(pdf_input, root / "out")
    check.assertEqual(result["markdown"], "# 本地解析")
    check.assertEqual(result["source_path"], pdf_path)
    passed.append("执行入口通过图保留本地 PDF 分支")

    for invalid in ({}, {"source_path": None}, {"source_path": root / "missing.pdf"}):
        before = dict(invalid)
        with check.assertRaises((ValueError, FileNotFoundError)):
            graph.invoke(invalid)
        check.assertEqual(invalid, before)
    for invalid in ({}, {"file_type": "other"}):
        with check.assertRaises(ValueError):
            route_document(invalid)
    with patch("mineru_api.parse_remote_pdf", side_effect=RuntimeError("service failed")):
        stream = graph.stream(pdf_input, stream_mode="updates")
        check.assertEqual(set(next(stream)), {"dispatch_task"})
        with check.assertRaisesRegex(RuntimeError, "service failed"):
            next(stream)
    check.assertEqual(pdf_input, {"source_path": str(pdf_path)})
    passed.append("无效输入/路由拒绝，解析失败停止且不输出半成品更新")

    blank = root / "blank.md"
    blank.write_text(" ", encoding="utf-8")
    with patch("mineru_api.parse_remote_pdf", return_value=blank):
        with check.assertRaises(ValueError):
            graph.invoke(pdf_input)
    with check.assertRaises(ValueError):
        graph.invoke({"source_path": blank})
    passed.append("空正文和无效解析产物不进入成功结果")

    another = root / "另一份.md"
    another.write_text("独立文档", encoding="utf-8")
    first = graph.invoke(initial)
    second = graph.invoke({"source_path": another})
    check.assertEqual(first["markdown"], "# 门店制度")
    check.assertEqual(second["markdown"], "独立文档")
    check.assertEqual(second["source_path"], another)
    check.assertNotEqual(first["markdown_path"], second["markdown_path"])
    passed.append("同一编译图多次执行时，文档状态互不串用")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组 LangGraph 状态与分流检查。")
