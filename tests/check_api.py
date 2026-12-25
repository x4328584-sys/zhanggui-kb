"""服务器适配的行为检查；不访问网络，不含额外测试函数。"""

import io
from pathlib import Path
import sys
import tempfile
from unittest import TestCase
from unittest.mock import MagicMock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mineru_api import api_request, download_result, parse_remote_pdf, upload_pdf, wait_for_job
from state import WorkflowState
from workflow import run_initial_nodes

check = TestCase()
base = "http://mineru.example:8000"
passed = []
with tempfile.TemporaryDirectory(prefix="zhanggui_api_tests_") as temporary:
    root = Path(temporary)
    pdf = root / "样例.pdf"
    pdf.write_bytes(b"%PDF-1.7\nAPI fixture")
    session = MagicMock()
    session.headers = {}
    response = MagicMock(status_code=200)
    session.request.return_value = response
    check.assertIs(api_request(session, base, "GET", "/v1/health"), response)
    check.assertFalse(session.request.call_args.kwargs["allow_redirects"])
    for target in ["http://other.example/upload", "http://127.0.0.1:9999/upload", "file:///tmp/a"]:
        session.request.reset_mock()
        with check.assertRaises(ValueError):
            api_request(session, base, "PUT", target)
        session.request.assert_not_called()
    for status in [302, 401, 500]:
        response.status_code = status
        with check.assertRaises(RuntimeError):
            api_request(session, base, "GET", "/v1/health")
    passed.append("同源限定/禁止重定向/HTTP错误")

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("sample/full.md", "# 解析结果\n\n![图](images/chart.png)\n")
        bundle.writestr("sample/images/chart.png", b"image-fixture")
    completed = {
        "job_id": "job-1", "status": "completed",
        "files": [{"status": "completed", "output_files": {"zip": {"file_id": "zip-1"}}}],
    }
    payloads = [
        {"id": "up-1", "status": "pending", "upload_url": "/v1/uploads/up-1/content", "upload_method": "PUT", "upload_headers": {}},
        {},
        {"status": "completed", "file": {"id": "pdf-1"}},
        {"job_id": "job-1", "status": "queued"},
        completed,
        {},
    ]
    replies = []
    for payload in payloads:
        reply = MagicMock(status_code=200)
        reply.__enter__.return_value = reply
        reply.json.return_value = payload
        replies.append(reply)
    replies[-1].iter_content.return_value = [archive.getvalue()]
    session = MagicMock()
    session.headers = {}
    session.__enter__.return_value = session
    session.request.side_effect = replies
    with patch("mineru_api.requests.Session", return_value=session), patch("mineru_api.time.sleep"):
        result = run_initial_nodes(WorkflowState(source_path=pdf), root / "out", api_url=base, api_key="test-only-key")
    check.assertEqual(result["file_type"], "pdf")
    check.assertEqual(result["source_path"], pdf)
    check.assertIn("![图](images/chart.png)", result["markdown"])
    check.assertTrue((result["asset_base_dir"] / "images/chart.png").is_file())
    check.assertEqual(session.headers["Authorization"], "Bearer test-only-key")
    check.assertFalse(session.trust_env)
    submitted = session.request.call_args_list[3].kwargs["json"]
    check.assertEqual(submitted["tier"], "basic")
    check.assertEqual(submitted["files"][0]["page_range"], "all")
    check.assertEqual(submitted["output_formats"], ["zip"])
    job_file = next((root / "out").rglob("job.json"))
    check.assertNotIn("test-only-key", job_file.read_text(encoding="utf-8"))
    passed.append("上传到下载完整流程/basic/全部页/图片资源/无本地引擎/状态不含密钥")

    deduplicated = MagicMock(status_code=200)
    deduplicated.__enter__.return_value = deduplicated
    deduplicated.json.return_value = {"id": "up-1", "status": "completed", "file": {"id": "pdf-1"}}
    session = MagicMock()
    session.request.return_value = deduplicated
    check.assertEqual(upload_pdf(session, base, pdf), "pdf-1")
    check.assertEqual(session.request.call_count, 1)
    passed.append("重复文件秒传时跳过PUT和complete")

    for status in ["partial", "failed", "canceled", "unexpected"]:
        with check.assertRaises(RuntimeError):
            wait_for_job(session, base, {"job_id": "job-1", "status": status}, root, 10)
    with check.assertRaisesRegex(RuntimeError, "未自动取消"):
        wait_for_job(session, base, {"job_id": "job-1", "status": "running"}, root, 0)
    passed.append("失败/部分完成/取消/未知状态/超时明确报错")

    for index, filename in enumerate(["../escaped.md", "/absolute.md", "C:/drive.md", "a\\bad.md"]):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            member = zipfile.ZipInfo()
            member.filename = filename
            bundle.writestr(member, "untrusted")
        reply = MagicMock(status_code=200)
        reply.__enter__.return_value = reply
        reply.iter_content.return_value = [archive.getvalue()]
        session = MagicMock()
        session.request.return_value = reply
        run_dir = root / f"unsafe-{index}"
        run_dir.mkdir()
        with check.assertRaisesRegex(RuntimeError, "不安全"):
            download_result(session, base, "zip-1", run_dir)
    check.assertFalse((root / "escaped.md").exists())
    passed.append("ZIP路径穿越/绝对路径/Windows盘符和反斜杠")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组远程适配行为检查。")
