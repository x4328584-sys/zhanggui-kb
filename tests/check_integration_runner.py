"""集成测试脚本自身的离线验证；用模拟外部服务验证断言能发现错误。"""

from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from image_processing import ImageConfig
import integration_md_img_split as runner
from integration_md_img_split import prepare_test_input, run_integration
from kb.import_process.node_document_split import SplitConfig

check = TestCase()
passed = []
config = ImageConfig(vl_base_url="https://vl.example/v1", vl_api_key="test", vl_model="test",
                     minio_endpoint="https://storage.example", minio_access_key="test", minio_secret_key="test",
                     minio_bucket="documents", minio_public_base_url="https://storage.example/documents")
picture = (Path(__file__).parent / "fixtures/images/page_3_image_9.jpg").read_bytes()
with tempfile.TemporaryDirectory(prefix="zhanggui_integration_checks_") as temporary:
    root = Path(temporary)
    source = root / "input.md"
    source.write_text("纯文本", encoding="utf-8")
    with check.assertRaisesRegex(ValueError, "至少引用"):
        prepare_test_input(source, root / "plain", config.max_image_bytes)
    source.write_text("![图](missing.jpg)", encoding="utf-8")
    with check.assertRaisesRegex(ValueError, "缺失"):
        prepare_test_input(source, root / "missing", config.max_image_bytes)
    (root / "image.jpg").write_bytes(picture)
    original = b"\xef\xbb\xbf" + "# 测试\r\n\r\n![一](image.jpg)\r\n\r\n## 二\r\n\r\n![二](image.jpg)\r\n".encode("utf-8")
    source.write_bytes(original)
    staged, hashes, references = prepare_test_input(source, root / "prepare", config.max_image_bytes)
    check.assertEqual(staged.read_bytes(), original)
    check.assertEqual((staged.parent / "image.jpg").read_bytes(), picture)
    check.assertEqual((len(hashes), references), (1, 2))
    passed.append("缺图/无图片明确失败，准备输入保留BOM和CRLF，原目录不变")

    client = MagicMock()
    client.bucket_exists.return_value = True
    client.remove_objects.return_value = []
    session = MagicMock()
    session.__enter__.return_value = session
    summary_response = MagicMock(status_code=200)
    summary_response.__enter__.return_value = summary_response
    summary_response.json.return_value = {"choices": [{"message": {"content": "图中有 [设置] *选项*，状态正常。"}}]}
    session.post.return_value = summary_response
    image_response = MagicMock(status_code=200)
    image_response.__enter__.return_value = image_response
    image_response.iter_content.return_value = [picture]
    session.get.return_value = image_response
    with patch("image_processing.Minio", return_value=client), patch("requests.Session", return_value=session):
        report_path = run_integration(source, root / "success", config, SplitConfig())
    report = json.loads(report_path.read_text(encoding="utf-8"))
    check.assertEqual(report["status"], "PASS")
    check.assertEqual(report["image_references"], 2)
    check.assertEqual(report["unique_images"], 1)
    check.assertEqual(report["verified_image_links"], 1)
    check.assertEqual(session.post.call_count, 1)
    check.assertEqual(client.put_object.call_count, 1)
    check.assertEqual(session.get.call_count, 1)
    check.assertEqual(source.read_bytes(), original)
    passed.append("真实图联动两节点；摘要Alt转义、去重、状态、切片、JSON和图片哈希验证通过（外部服务模拟）")

    image_response.iter_content.return_value = [b"wrong image bytes"]
    with patch("image_processing.Minio", return_value=client), patch("requests.Session", return_value=session):
        with check.assertRaisesRegex(AssertionError, "哈希不一致"):
            run_integration(source, root / "bad-hash", config, SplitConfig())
    check.assertFalse(list((root / "bad-hash").rglob("integration_report.json")))
    passed.append("图片内容被替换时集成测试失败，不生成PASS报告")

    for kind in (ValueError, ImportError, AssertionError, RuntimeError):
        stream = StringIO()
        with patch.object(sys, "argv", ["integration_md_img_split.py", "--live"]), \
             patch.object(runner, "configure_logging", side_effect=kind("SYNTH_ERROR_BODY")), \
             redirect_stderr(stream), check.assertLogs(runner.logger, level="ERROR") as errors:
            check.assertEqual(runner.main(), 1)
        for message in (stream.getvalue(), "\n".join(errors.output)):
            check.assertNotIn("SYNTH_ERROR_BODY", message)
            check.assertIn(kind.__name__, message)
            check.assertRegex(message, r"integration_md_img_split\.py:\d+")
            check.assertNotIn("Traceback", message)
    passed.append("四类异常统一非零退出，错误流排除正文并保留类型与位置")

    script = Path(__file__).parent / "integration_md_img_split.py"
    without_live = subprocess.run([sys.executable, str(script)], capture_output=True)
    check.assertEqual(without_live.returncode, 2)
    missing_env = subprocess.run([sys.executable, str(script), "--live", "--env-file", str(root / "missing.env"),
                                  "--output-dir", str(root / "cli")], capture_output=True)
    check.assertEqual(missing_env.returncode, 1)
    passed.append("真实服务须显式启动，缺.env返回失败状态码")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组集成测试脚本离线检查；不代表真实服务联调通过。")
