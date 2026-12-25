"""图片节点行为验证：真实语法解析和 LangGraph，外部 HTTP/MinIO 用模拟客户端。"""

import json
from pathlib import Path
import sys
import tempfile
from unittest import TestCase
from unittest.mock import MagicMock, patch

from PIL import Image
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from image_processing import (
    ImageConfig, TokenBucket, cleanup_image_objects, load_image_config,
    process_images, read_image_asset, scan_markdown_images, summarize_image,
)
from workflow import build_workflow

check = TestCase()
passed = []
config = ImageConfig(
    vl_base_url="https://vl.example/v1", vl_api_key="test-vl-secret", vl_model="test-vision",
    minio_endpoint="https://storage.example", minio_access_key="test-access",
    minio_secret_key="test-storage-secret", minio_bucket="documents",
    minio_public_base_url="https://images.example/documents", requests_per_minute=6000,
)
good = MagicMock(status_code=200)
good.__enter__.return_value = good
good.json.return_value = {"choices": [{"message": {"content": "网关设置：设备 [A] | 状态正常。"}}]}
client = MagicMock()
client.bucket_exists.return_value = True
client.remove_objects.return_value = iter(())
session = MagicMock()
session.__enter__.return_value = session
session.post.return_value = good

with tempfile.TemporaryDirectory(prefix="zhanggui_image_tests_") as temporary:
    root = Path(temporary)
    image_dir = root / "images"
    image_dir.mkdir()
    picture = image_dir / "图 (1).png"
    Image.new("RGB", (24, 24), (120, 130, 140)).save(picture)
    duplicate = image_dir / "same.png"
    duplicate.write_bytes(picture.read_bytes())
    md = root / "manual.md"
    original = (
        '# 设备\r\n\r\n![旧图](<images/图 (1).png> "标题")\r\n'
        '![第二张][ref]\r\n\r\n[ref]: images/same.png "引用标题"\r\n'
        '![远程](https://example.com/a.png)\r\n'
        '`![代码](images/same.png)`\r\n'
        '```md\r\n![代码块](images/same.png)\r\n```\r\n'
        '    ![缩进代码](images/same.png)\r\n'
        '\r\n![缺图](images/missing.png)\r\n'
        '\\![转义图片](images/same.png)\r\n'
    )
    md.write_bytes(original.encode("utf-8"))
    refs, warnings = scan_markdown_images(original, root)
    check.assertEqual(len(refs), 2)
    check.assertEqual(len(warnings), 1)
    check.assertEqual(original[refs[0]["start"]:refs[0]["end"]], '![旧图](<images/图 (1).png> "标题")')
    check.assertEqual(original[refs[1]["start"]:refs[1]["end"]], '![第二张][ref]')
    table_refs, _ = scan_markdown_images('| 图 |\n| --- |\n| ![](images/same.png) |\n', root)
    check.assertEqual(len(table_refs), 1)
    for source in ["../outside.png", "%2e%2e/outside.png", "/outside.png"]:
        with check.assertRaises(ValueError):
            scan_markdown_images(f"![图]({source})", root)
    passed.append("扫描支持括号/中文/引用式图片/CRLF，跳过代码和远程图，缺图报告，越界拒绝")

    asset = read_image_asset(picture, 1024 * 1024)
    check.assertEqual(asset["sha256"], read_image_asset(duplicate, 1024 * 1024)["sha256"])
    check.assertEqual(asset["mime"], "image/png")
    with check.assertRaises(ValueError):
        read_image_asset(picture, 1)
    invalid = image_dir / "fake.png"
    invalid.write_text("not an image", encoding="utf-8")
    with check.assertRaises(ValueError):
        read_image_asset(invalid, 1024)
    passed.append("真实图片格式与大小校验，按内容哈希去重")

    with check.assertRaisesRegex(ValueError, "VL_BASE_URL.*MINIO_PUBLIC_BASE_URL"):
        load_image_config({})
    config_env = {
        "VL_BASE_URL": config.vl_base_url, "VL_API_KEY": config.vl_api_key, "VL_MODEL": config.vl_model,
        "MINIO_ENDPOINT": config.minio_endpoint, "MINIO_ACCESS_KEY": config.minio_access_key,
        "MINIO_SECRET_KEY": config.minio_secret_key, "MINIO_BUCKET": config.minio_bucket,
        "MINIO_PUBLIC_BASE_URL": config.minio_public_base_url,
    }
    loaded = load_image_config(config_env)
    check.assertNotIn(config.vl_api_key, repr(loaded))
    check.assertNotIn(config.minio_secret_key, repr(loaded))
    shared = {**config_env, "VL_BASE_URL": "", "VL_API_KEY": "",
              "OPENAI_API_BASE": config.vl_base_url, "OPENAI_API_KEY": config.vl_api_key,
              "LLM_DEFAULT_MODEL": "qwen-flash", "LLM_DEFAULT_TEMPERATURE": "0.1"}
    shared_before = dict(shared)
    alias_config = load_image_config(shared)
    check.assertEqual(shared, shared_before)
    check.assertEqual(alias_config.vl_base_url, config.vl_base_url)
    check.assertEqual(alias_config.vl_api_key, config.vl_api_key)
    check.assertEqual(alias_config.vl_model, config.vl_model)
    check.assertEqual(alias_config.temperature, 0.1)
    dedicated = load_image_config({**shared, "VL_API_KEY": "dedicated-test-key",
                                  "VL_BASE_URL": "https://dedicated.example/v1", "VL_TEMPERATURE": "0.2"})
    check.assertEqual(dedicated.vl_api_key, "dedicated-test-key")
    check.assertEqual(dedicated.vl_base_url, "https://dedicated.example/v1")
    check.assertEqual(dedicated.temperature, 0.2)
    for key, value in [("VL_RPM", "nan"), ("VL_RPM", "0"), ("VL_TIMEOUT", "inf"),
                       ("MINIO_IMAGE_PREFIX", "../all"), ("MINIO_ENDPOINT", "https://x/bucket"),
                       ("VL_TEMPERATURE", "nan"), ("VL_TEMPERATURE", "2")]:
        with check.assertRaises(ValueError):
            load_image_config({**config_env, key: value})
    passed.append("配置一次报告缺项，拒绝无效限流和端点，repr 不显示密钥")

    with patch("image_processing.time.monotonic", side_effect=[0, 0, 0.25, 1]), patch("image_processing.time.sleep") as sleep:
        bucket = TokenBucket(60)
        bucket.acquire()
        bucket.acquire()
        sleep.assert_called_once_with(0.75)
    busy = MagicMock(status_code=429, headers={"Retry-After": "3"})
    busy.__enter__.return_value = busy
    retry_session = MagicMock()
    retry_session.post.side_effect = [requests.ConnectionError(), busy, good]
    limiter = MagicMock()
    with patch("image_processing.time.sleep") as sleep:
        summary = summarize_image(asset, config, limiter, retry_session)
    check.assertIn("网关", summary)
    check.assertEqual(retry_session.post.call_args.kwargs["json"]["temperature"], 0.1)
    check.assertEqual(retry_session.post.call_args.kwargs["json"]["model"], config.vl_model)
    check.assertEqual(limiter.acquire.call_count, 3)
    check.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 3])
    forbidden = MagicMock(status_code=401)
    forbidden.__enter__.return_value = forbidden
    retry_session.post.side_effect = None
    retry_session.post.return_value = forbidden
    retry_session.post.reset_mock()
    with check.assertRaisesRegex(RuntimeError, "HTTP 401"):
        summarize_image(asset, config, limiter, retry_session)
    check.assertEqual(retry_session.post.call_count, 1)
    passed.append("令牌桶等待准确；网络异常和429有限重试且重试计入限流；401不重试")

    with patch("image_processing.Minio", return_value=client), patch("image_processing.requests.Session", return_value=session):
        graph = build_workflow(image_config=config)
        initial = {"source_path": md}
        events = list(graph.stream(initial, stream_mode="updates"))
    check.assertEqual([key for event in events for key in event], ["dispatch_task", "read_markdown", "process_images"])
    result = events[-1]["process_images"]
    check.assertEqual(initial, {"source_path": md})
    check.assertEqual(md.read_bytes(), original.encode("utf-8"))
    check.assertEqual(result["markdown_path"], root / "new.md")
    check.assertEqual(len(result["image_results"]), 1)
    check.assertEqual(session.post.call_count, 1)
    check.assertEqual(client.put_object.call_count, 1)
    check.assertIn('![旧图；网关设置：设备 \\[A\\] \\| 状态正常。](<https://images.example/documents/', result["markdown"])
    check.assertIn('"引用标题"', result["markdown"])
    check.assertIn('`![代码](images/same.png)`', result["markdown"])
    check.assertIn('![缺图](images/missing.png)', result["markdown"])
    check.assertIn("\r\n", result["markdown"])
    check.assertEqual((result["image_manifest_path"].parent / "original.md").read_bytes(), original.encode("utf-8"))
    check.assertNotIn(config.vl_api_key, json.dumps(result, default=str))
    check.assertNotIn(config.minio_secret_key, result["image_manifest_path"].read_text(encoding="utf-8"))
    old_pointer = json.loads((root / "new.md.images.json").read_text(encoding="utf-8"))
    old_bytes = (root / "new.md").read_bytes()
    passed.append("真实图接入图片节点；重复图只摘要上传一次；Alt转义、原文备份、共享状态不含凭据")

    client.put_object.side_effect = RuntimeError("simulated upload failure")
    client.remove_objects.return_value = iter(())
    client.remove_objects.reset_mock()
    with patch("image_processing.Minio", return_value=client), patch("image_processing.requests.Session", return_value=session):
        with check.assertRaisesRegex(RuntimeError, "上传失败"):
            graph.invoke(initial)
    check.assertEqual((root / "new.md").read_bytes(), old_bytes)
    check.assertEqual(json.loads((root / "new.md.images.json").read_text(encoding="utf-8")), old_pointer)
    removed = [item.name for item in client.remove_objects.call_args.args[1]]
    check.assertTrue(set(removed).isdisjoint(old_pointer["objects"]))
    check.assertFalse((root / ".image-processing.lock").exists())
    client.put_object.side_effect = None
    passed.append("上传失败保留旧正文和清单，仅回滚本次对象，释放目录锁")

    client.remove_objects.reset_mock()
    client.remove_objects.return_value = iter(())
    with patch("image_processing.Minio", return_value=client), patch("image_processing.requests.Session", return_value=session):
        final = graph.invoke(initial)
    removed = [item.name for item in client.remove_objects.call_args.args[1]]
    check.assertEqual(removed, old_pointer["objects"])
    check.assertEqual(final["source_path"], md)
    check.assertEqual(final["file_type"], "markdown")
    check.assertNotEqual(final["image_results"][0]["url"], result["image_results"][0]["url"])
    before_calls = client.remove_objects.call_count
    unsafe = {**old_pointer, "objects": ["another-document/secret.png"]}
    check.assertTrue(cleanup_image_objects(client, config, unsafe, old_pointer["document_prefix"]))
    check.assertEqual(client.remove_objects.call_count, before_calls)
    passed.append("新结果成功后只删除旧清单图片；越界删除清单拒绝")

    for mode in ["vl_failure", "save_failure"]:
        before = (root / "new.md").read_bytes()
        before_pointer = (root / "new.md.images.json").read_bytes()
        with patch("image_processing.Minio", return_value=client), patch("image_processing.requests.Session", return_value=session):
            if mode == "vl_failure":
                session.post.return_value = forbidden
                with check.assertRaisesRegex(RuntimeError, "401"):
                    graph.invoke(initial)
                session.post.return_value = good
            else:
                with patch("image_processing.atomic_write_text", side_effect=OSError("disk full")):
                    with check.assertRaises(OSError):
                        graph.invoke(initial)
        check.assertEqual((root / "new.md").read_bytes(), before)
        check.assertEqual((root / "new.md.images.json").read_bytes(), before_pointer)
    passed.append("视觉模型或磁盘写入失败时不覆盖已有结果")

    plain = root / "plain.md"
    plain.write_text("# 纯文本", encoding="utf-8")
    with patch("image_processing.Minio") as unused_storage, patch("image_processing.requests.Session") as unused_http:
        plain_result = graph.invoke({"source_path": plain})
    unused_storage.assert_not_called()
    unused_http.assert_not_called()
    check.assertEqual(plain_result["markdown_path"], plain)
    check.assertEqual(plain_result["image_results"], [])
    (root / "new.md").write_text("用户修改过的结果", encoding="utf-8")
    with check.assertRaisesRegex(ValueError, "被修改"):
        graph.invoke(initial)
    other = root / "other.md"
    other.write_text("![图](images/same.png)", encoding="utf-8")
    with check.assertRaisesRegex(ValueError, "其他来源"):
        graph.invoke({"source_path": other})
    passed.append("无图片跳过外部服务；拒绝覆盖用户修改或其他文档的结果")

    # PDF 分支与真实图片处理节点连接，仅替换外部 PDF 服务适配层。
    pdf_dir = root / "pdf-output"
    pdf_dir.mkdir()
    pdf_md = pdf_dir / "document.md"
    (pdf_dir / "picture.png").write_bytes(picture.read_bytes())
    pdf_md.write_text("# PDF\n\n![图](picture.png)", encoding="utf-8")
    pdf = root / "source.pdf"
    pdf.write_bytes(b"%PDF-1.7\nfixture")
    with patch("mineru_api.parse_remote_pdf", return_value=pdf_md), patch(
        "image_processing.Minio", return_value=client
    ), patch("image_processing.requests.Session", return_value=session):
        pdf_graph = build_workflow(root / "outputs", api_url="http://mineru.example:8000", image_config=config)
        pdf_events = list(pdf_graph.stream({"source_path": pdf}, stream_mode="updates"))
    check.assertEqual([key for event in pdf_events for key in event], ["dispatch_task", "parse_pdf", "process_images"])
    pdf_result = pdf_events[-1]["process_images"]
    check.assertTrue(pdf_result["markdown_path"].is_file())
    passed.append("PDF解析分支成功进入真实图片节点并生成new.md")

    # 正文提交之后写最新指针失败，不得回滚新正文引用的对象。
    client.remove_objects.reset_mock()
    # 用 Path.replace 故障模拟替换最新清单失败，其他原子写入保持真实。
    original_replace = Path.replace
    def fail_pointer_replace(path, target):
        if str(target).endswith("new.md.images.json"):
            raise OSError("pointer disk failure")
        return original_replace(path, target)

    with patch("mineru_api.parse_remote_pdf", return_value=pdf_md), patch("image_processing.Minio", return_value=client), patch(
        "image_processing.requests.Session", return_value=session
    ), patch.object(Path, "replace", fail_pointer_replace):
        warning_result = pdf_graph.invoke({"source_path": pdf})
    check.assertTrue(any("清单写入失败" in warning for warning in warning_result["image_warnings"]))
    check.assertTrue(warning_result["markdown_path"].is_file())
    client.remove_objects.assert_not_called()
    passed.append("提交后清单写入失败保留新正文及其图片，不清理旧对象")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组图片处理检查。")
