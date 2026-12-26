"""真实工作流日志检查；外部服务仅注入错误，不调用付费 API。"""

import asyncio
import logging
from contextlib import ExitStack
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workflow import run_initial_nodes
from workflow_logging import _run_id, configure_logging, log_async_step, logger
from kb.import_process.node_document_split import SplitConfig


check = TestCase()
passed = []
with tempfile.TemporaryDirectory(prefix="zhanggui_logging_") as temporary, ExitStack() as cleanup:
    cleanup.callback(logging.shutdown)
    root = Path(temporary)
    source = root / "输入.md"
    source.write_text("PRIVATE_BODY。\n" * 8, encoding="utf-8")
    destination = configure_logging(root, "DEBUG")
    initial = {"source_path": source}
    result = run_initial_nodes(initial, root, split_config=SplitConfig(100, 20))
    text = destination.read_text(encoding="utf-8")
    for expected in ("[dispatch_task] 开始", "[route_document] 条件分支=markdown",
                     "[read_markdown] 完成", "无标题兜底", "JSON 备份完成",
                     "章节=1", "[node_document_split] 完成", "耗时=", "切分统计"):
        check.assertIn(expected, text)
    check.assertNotIn("PRIVATE_BODY", text)
    check.assertEqual(initial, {"source_path": source})
    check.assertEqual("".join(chunk["content"] for chunk in result["chunks"]), source.read_bytes().decode("utf-8"))
    runs = set(re.findall(r"run=([0-9a-f]{12})", text))
    check.assertEqual(len(runs), 1)
    run_initial_nodes(initial, root)
    check.assertEqual(len(set(re.findall(r"run=([0-9a-f]{12})", destination.read_text(encoding="utf-8")))), 2)
    passed.append("真实图各节点日志/无标题兜底/DEBUG细节/运行编号/正文不落日志/状态不变")

    pdf = root / "input.pdf"
    pdf.write_bytes(b"%PDF-1.7 fixture")
    error = RuntimeError("Bearer SECRET_KEY https://example.test/?X-Amz-Signature=SECRET_SIGNATURE")
    with patch("mineru_api.parse_remote_pdf", side_effect=error):
        with check.assertRaises(RuntimeError) as raised:
            run_initial_nodes({"source_path": pdf}, root, api_url="http://example.test", api_key="SECRET_KEY")
    check.assertIs(raised.exception, error)
    text = destination.read_text(encoding="utf-8")
    for forbidden in ("SECRET_KEY", "SECRET_SIGNATURE", "Bearer", "X-Amz-Signature"):
        check.assertNotIn(forbidden, text)
    check.assertIn("[parse_pdf] 失败", text)
    check.assertIn("异常类型=RuntimeError", text)
    check.assertIn("位置=", text)
    passed.append("失败节点/错误类型与位置/保留原异常/密钥和签名不落日志")

    custom = root / "custom" / "test.log"
    configure_logging(root, "INFO", custom)
    run_initial_nodes(initial, root, split_config=SplitConfig(100, 20))
    text = custom.read_text(encoding="utf-8")
    check.assertNotIn("章节=1", text)
    check.assertEqual(text.count("[dispatch_task] 开始"), 1)
    configure_logging(root, "WARNING", custom)
    run_initial_nodes(initial, root)
    text = custom.read_text(encoding="utf-8")
    check.assertEqual(text.count("[dispatch_task] 开始"), 1)
    passed.append("自定义文件/级别过滤/重复初始化不重复输出")

    entry = Path(__file__).resolve().parents[1] / "main.py"
    for source_arg, expected_code in ((source, 0), (root / "missing.md", 1)):
        target_log = root / f"cli-{expected_code}.log"
        process = subprocess.run([sys.executable, str(entry), str(source_arg), "--split-document",
                                  "--output-dir", str(root), "--log-file", str(target_log)], capture_output=True)
        check.assertEqual(process.returncode, expected_code)
        check.assertTrue(target_log.is_file())
        cli_text = target_log.read_text(encoding="utf-8")
        check.assertIn("[run_initial_nodes] " + ("完成" if expected_code == 0 else "失败"), cli_text)
        check.assertNotIn(b"Traceback", process.stderr)
    passed.append("真实命令行成功/失败均落日志/退出码不变")

    async def cancel_in_flight():
        entered = asyncio.Event()

        @log_async_step
        async def waiting_node():
            entered.set()
            await asyncio.Event().wait()

        async def invoke():
            previous = _run_id.get()
            try:
                await waiting_node()
            finally:
                check.assertEqual(_run_id.get(), previous)

        task = asyncio.create_task(invoke())
        await entered.wait()
        task.cancel("private-cancel-detail")
        with check.assertRaises(asyncio.CancelledError) as raised:
            await task
        check.assertEqual(raised.exception.args, ("private-cancel-detail",))
        check.assertTrue(task.cancelled())

    cancelled = configure_logging(root, "INFO", root / "cancel.log")
    asyncio.run(cancel_in_flight())
    text = cancelled.read_text(encoding="utf-8")
    check.assertEqual(text.count("[waiting_node]"), 2)
    check.assertEqual(text.count("[waiting_node] 开始"), 1)
    check.assertRegex(text, r"INFO .*?\[waiting_node\] 取消 \| 耗时=\d+\.\d+s")
    check.assertNotIn("private-cancel-detail", text)
    check.assertNotIn("ERROR", text)
    check.assertEqual(len(set(re.findall(r"run=([0-9a-f]{12})", text))), 1)
    passed.append("异步取消/单一终态与耗时/取消原因不落日志/运行编号恢复")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.addHandler(logging.NullHandler())

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组日志行为检查。")
