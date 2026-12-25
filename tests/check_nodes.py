"""节点行为检查；模拟外部解析引擎，不下载模型、不上传文件。"""

from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from state import WorkflowState
from nodes import dispatch_task, parse_pdf, read_markdown
from workflow import run_initial_nodes


real_run = subprocess.run


def emit_markers(**kwargs):
    check.assertEqual(kwargs.get("stdout"), subprocess.DEVNULL)
    check.assertEqual(kwargs.get("stderr"), subprocess.DEVNULL)
    return real_run([sys.executable, "-c",
                     "import sys;print('SYNTH_OUT');print('SYNTH_ERR',file=sys.stderr)"], **kwargs)


def fake_mineru(command, **kwargs):
    """测试专用：核对完整文档转换参数，并生成可预测的 Markdown 产物。"""
    assert command[1] == "parse"
    assert command[command.index("--pages") + 1] == "all"
    assert command[command.index("--tier") + 1] == "basic"
    assert kwargs["check"] is True
    assert kwargs["timeout"] == 42
    output = Path(command[command.index("-o") + 1])
    output.write_text("# 测试标题\n\n| 项目 | 值 |\n| --- | --- |\n| A | 1 |\n", encoding="utf-8")
    emit_markers(**kwargs)
    return subprocess.CompletedProcess(command, 0)


check = TestCase()
passed = []
with tempfile.TemporaryDirectory(prefix="zhanggui_tests_") as temporary:
    root = Path(temporary)
    markdown = root / "中文 空格.MD"
    original = "# 标题\r\n\r\n![图](images/a.png)\r\n"
    markdown.write_bytes(b"\xef\xbb\xbf" + original.encode("utf-8"))
    pdf = root / "中文 手册.PDF"
    # 仅测试路由的文件头，不是可供真实引擎解析的 PDF。
    pdf.write_bytes(b"%PDF-1.7\nmock fixture")

    with patch("nodes.subprocess.run") as runner:
        result = run_initial_nodes(WorkflowState(source_path=markdown), root / "unused")
    check.assertEqual(result["markdown"], original)
    check.assertEqual(result["asset_base_dir"], root)
    check.assertEqual(result["file_type"], "markdown")
    runner.assert_not_called()
    check.assertFalse((root / "unused").exists())
    check.assertEqual(dispatch_task(WorkflowState(source_path=pdf))["file_type"], "pdf")
    alternate = root / "说明.markdown"
    alternate.write_text("正文", encoding="utf-8")
    check.assertEqual(dispatch_task(WorkflowState(source_path=alternate))["file_type"], "markdown")
    passed.append("Markdown/BOM/换行/中文空格路径/大小写路由/不依赖解析器")

    with check.assertRaises(FileNotFoundError):
        dispatch_task(WorkflowState(source_path=root / "missing.pdf"))
    with check.assertRaises(ValueError):
        dispatch_task(WorkflowState(source_path=root))
    for name, content in [("bad.txt", b"text"), ("empty.md", b""), ("fake.pdf", b"not PDF")]:
        invalid = root / name
        invalid.write_bytes(content)
        with check.assertRaises(ValueError):
            dispatch_task(WorkflowState(source_path=invalid))
    with check.assertRaises(ValueError):
        read_markdown(WorkflowState(source_path=pdf))
    with check.assertRaises(ValueError):
        parse_pdf(WorkflowState(source_path=markdown))
    blank = root / "blank.md"
    blank.write_text(" \n\t", encoding="utf-8")
    with check.assertRaises(ValueError):
        read_markdown(WorkflowState(source_path=blank))
    bad_encoding = root / "encoding.md"
    bad_encoding.write_bytes(b"\xff\xfe")
    with check.assertRaises(UnicodeError):
        read_markdown(WorkflowState(source_path=bad_encoding))
    passed.append("无效路径/目录/不支持格式/空文件/伪PDF/空正文/错误编码")

    for timeout in [0, -1, float("inf"), float("nan")]:
        with check.assertRaises(ValueError):
            parse_pdf(WorkflowState(source_path=pdf), timeout_seconds=timeout)
    with check.assertRaises(ValueError):
        parse_pdf(WorkflowState(source_path=pdf), tier="unknown")
    with patch("nodes.shutil.which", return_value=None):
        with check.assertRaisesRegex(RuntimeError, "找不到 MinerU"):
            parse_pdf(WorkflowState(source_path=pdf), root / "not_created")
    check.assertFalse((root / "not_created").exists())
    passed.append("无效超时/解析器缺失时明确失败")

    with patch("nodes.shutil.which", return_value="mock-mineru-kit"), patch(
        "nodes.subprocess.run", side_effect=fake_mineru
    ):
        first = run_initial_nodes(WorkflowState(source_path=pdf), root / "out", timeout_seconds=42)
        second = run_initial_nodes(WorkflowState(source_path=pdf), root / "out", timeout_seconds=42)
    check.assertEqual(first["source_path"], pdf)
    check.assertEqual(first["file_type"], "pdf")
    check.assertIn("| A | 1 |", first["markdown"])
    check.assertTrue(first["markdown_path"].is_file())
    check.assertEqual(first["asset_base_dir"], first["markdown_path"].parent)
    check.assertNotEqual(first["markdown_path"], second["markdown_path"])
    check.assertTrue(first["markdown_path"].is_file())
    for parsed in (first, second):
        summary = (parsed["asset_base_dir"] / "mineru.log").read_text(encoding="utf8")
        check.assertNotIn("SYNTH_", summary)
        check.assertRegex(summary, r"^stage=complete exit_code=0 elapsed_ms=\d+\n$")
    passed.append("PDF调用参数/全文页码/返回正文/保留日志/重复运行隔离")

    with patch("nodes.shutil.which", return_value="mock-mineru-kit"):
        for error, message in [
            (subprocess.TimeoutExpired("mineru-kit", 42), "解析超过"),
            (subprocess.CalledProcessError(7, "mineru-kit"), "退出码 7"),
            (OSError("SYNTH_OS"), "无法启动"),
        ]:
            def failing(command, **kwargs):
                emit_markers(**kwargs)
                raise error
            target = root / "failures" / type(error).__name__
            with patch("nodes.subprocess.run", side_effect=failing):
                with check.assertRaisesRegex(RuntimeError, message) as caught:
                    parse_pdf(WorkflowState(source_path=pdf), target)
            check.assertNotIn("SYNTH_", str(caught.exception))
            log, = target.rglob("mineru.log")
            summary = log.read_text(encoding="utf8")
            check.assertNotIn("SYNTH_", summary)
            stage, code = {subprocess.TimeoutExpired: ("timeout", "none"),
                           subprocess.CalledProcessError: ("failed", "7"),
                           OSError: ("start_failed", "none")}[type(error)]
            check.assertRegex(summary, rf"^stage={stage} exit_code={code} elapsed_ms=\d+\n$")
        with patch("nodes.subprocess.run", side_effect=subprocess.CalledProcessError(7, "mineru-kit")), \
             patch.object(Path, "write_text", side_effect=OSError("SYNTH_WRITE")), \
             check.assertLogs("zhanggui", level="WARNING") as logs:
            with check.assertRaisesRegex(RuntimeError, "退出码 7") as caught:
                parse_pdf(WorkflowState(source_path=pdf), root / "write-failure")
        check.assertNotIn("SYNTH_", str(caught.exception) + str(logs.output))
        check.assertIn("OSError", str(logs.output))
        with patch("nodes.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
            with check.assertRaisesRegex(RuntimeError, "未生成"):
                parse_pdf(WorkflowState(source_path=pdf), root / "missing_output")
    passed.append("超时/非零退出/启动失败/成功却无产物")

    for content in [b"", b" \n", b"\xff\xfe"]:
        prepared = Path(tempfile.mkdtemp(dir=root))
        (prepared / "document.md").write_bytes(content)
        with patch("nodes.shutil.which", return_value="mock-mineru-kit"), patch(
            "nodes.tempfile.mkdtemp", return_value=str(prepared)
        ), patch("nodes.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
            with check.assertRaisesRegex(RuntimeError, "无法使用"):
                parse_pdf(WorkflowState(source_path=pdf), root / "bad_output")
    passed.append("解析产物为空/全空白/编码损坏时拒绝成功")

    main_path = Path(__file__).resolve().parents[1] / "main.py"
    success = subprocess.run([sys.executable, str(main_path), str(markdown)], capture_output=True)
    failure = subprocess.run([sys.executable, str(main_path), str(root / "missing.pdf")], capture_output=True)
    check.assertEqual(success.returncode, 0)
    check.assertEqual(failure.returncode, 1)
    check.assertNotIn(b"Traceback", failure.stderr)
    passed.append("真实命令行成功/失败状态码及友好错误")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组本地节点行为检查。")
