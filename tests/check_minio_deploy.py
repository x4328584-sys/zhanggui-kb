"""离线验证 MinIO 初始化权限、真实 SDK 签名和可复制部署包。"""

import ast
import base64
import gzip
import hashlib
import json
from pathlib import Path
import runpy
import sys
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from minio import Minio
from minio.error import S3Error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from image_processing import ImageConfig, upload_image_asset

check = TestCase()
root = Path(__file__).resolve().parents[1]
check_env = {
    "MINIO_ROOT_USER": "test-admin", "MINIO_ROOT_PASSWORD": "test-admin-only-secret",
    "MINIO_APP_USER": "test-app", "MINIO_APP_PASSWORD": "test-app-only-secret",
    "MINIO_BUCKET": "zhanggui-images",
}
client, admin = MagicMock(), MagicMock()
client.bucket_exists.return_value = False
admin.user_info.return_value = '{"policyName":""}'
client.get_bucket_policy.side_effect = S3Error(MagicMock(status=404), "NoSuchBucketPolicy", None, None, None, None)
with patch.dict("os.environ", check_env), patch("urllib.request.urlopen"), patch(
    "minio.Minio", return_value=client
), patch("minio.MinioAdmin", return_value=admin):
    runpy.run_path(str(root / "deploy/minio/initialize.py"), run_name="__main__")
client.make_bucket.assert_called_once_with("zhanggui-images")
client.set_bucket_policy.assert_not_called()
admin.user_add.assert_called_once_with("test-app", "test-app-only-secret")
admin.attach_policy.assert_called_once_with(["zhanggui-images-app"], user="test-app")
policy = admin.policy_add.call_args.kwargs["policy"]
check.assertEqual(policy["Statement"][1]["Resource"], ["arn:aws:s3:::zhanggui-images/zhanggui-images/*"])
check.assertFalse(any(action.startswith("admin:") or action == "s3:*"
                      for rule in policy["Statement"] for action in rule["Action"]))
client.bucket_exists.return_value = True
client.make_bucket.reset_mock()
admin.attach_policy.reset_mock()
admin.user_info.return_value = '{"policyName":"zhanggui-images-app"}'
with patch.dict("os.environ", check_env), patch("urllib.request.urlopen"), patch(
    "minio.Minio", return_value=client
), patch("minio.MinioAdmin", return_value=admin):
    runpy.run_path(str(root / "deploy/minio/initialize.py"), run_name="__main__")
client.make_bucket.assert_not_called()
check.assertEqual(client.get_bucket_policy.call_count, 2)
client.set_bucket_policy.assert_not_called()
client.delete_bucket_policy.assert_not_called()
admin.attach_policy.assert_not_called()
print("PASS: private bucket initialization and application policy scope")

settings = ImageConfig(vl_base_url="https://vl.example/v1", vl_api_key="test-key", vl_model="test-model",
                       minio_endpoint="https://storage.example", minio_access_key="test-app",
                       minio_secret_key="test-app-only-secret", minio_bucket="zhanggui-images",
                       minio_public_base_url="https://storage.example/zhanggui-images", minio_url_mode="presigned")
real_sdk = Minio("storage.example", access_key=settings.minio_access_key,
                 secret_key=settings.minio_secret_key, secure=True, region="us-east-1")
asset = {"sha256": "a" * 64, "extension": ".jpg", "data": b"fixture", "mime": "image/jpeg", "summary": "测试摘要"}
with patch.object(real_sdk, "put_object") as upload:
    result = upload_image_asset(real_sdk, settings, asset, "zhanggui-images/test/run/")
check.assertEqual(upload.call_args.args[0], "zhanggui-images")
query = parse_qs(urlsplit(result["url"]).query)
check.assertEqual(query["X-Amz-Expires"], ["604800"])
check.assertIn("X-Amz-Signature", query)
check.assertNotIn(settings.minio_secret_key, result["url"])
with patch.object(real_sdk, "put_object"), patch.object(real_sdk, "presigned_get_object", side_effect=RuntimeError()):
    with check.assertRaisesRegex(RuntimeError, "签名失败"):
        upload_image_asset(real_sdk, settings, asset, "zhanggui-images/test/run/")
print("PASS: real SDK creates 7-day signed read URL; signing errors are explicit")

command = (root / ".local/install-minio-console.txt").read_text(encoding="utf-8")
check.assertTrue(command.startswith("python3 - <<'MINIO_DEPLOY'\n"))
check.assertTrue(command.endswith("MINIO_DEPLOY\n"))
body = command.split("\n", 1)[1].rsplit("MINIO_DEPLOY\n", 1)[0]
tree = ast.parse(body)
assignments = {node.targets[0].id: node.value.value for node in tree.body
               if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
               and isinstance(node.value, ast.Constant)}
raw = gzip.decompress(base64.b64decode(assignments["payload"]))
check.assertEqual(hashlib.sha256(raw).hexdigest(), assignments["expected_sha256"])
bundle = json.loads(raw)
check.assertEqual(set(bundle["files"]), {"Dockerfile", "compose.yaml", "initialize.py", ".dockerignore", ".env"})
check.assertNotIn("OPENAI_API_KEY", bundle["files"][".env"])
check.assertNotIn("MINERU_API_KEY", bundle["files"][".env"])
ast.parse(bundle["files"]["initialize.py"])
check.assertIn("--no-deps", body)
check.assertNotIn("ssh", body.lower())
check.assertNotIn("down", body)
print("PASS: console command syntax, checksum, payload scope and no SSH/destructive teardown")
print("Passed 3 deployment checks; no remote Docker service was used.")
