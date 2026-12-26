"""只解析两个受控模板，使用替身校验鉴权和建桶逻辑。不运行安装包或 Docker。"""
import io
import json
import os
from pathlib import Path
import runpy
import secrets
import sys
import unittest
from unittest.mock import MagicMock, patch

import yaml
from minio.error import S3Error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.milvus.server_install import verify_api


def services(name):
    path = ROOT / "deploy" / name / "compose.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]


def policy_error(code, status):
    return S3Error(MagicMock(status=status), code, "private-marker", None, None, None)


def initialize():
    env = {f"MINIO_{role}_{key}": secrets.token_hex(16)
           for role in ("ROOT", "APP") for key in ("USER", "PASSWORD")}
    env["MINIO_BUCKET"] = services("minio")["initialize"]["environment"]["MINIO_BUCKET"]
    with patch.dict(os.environ, env), patch("urllib.request.urlopen"):
        runpy.run_path(str(ROOT / "deploy/minio/initialize.py"), run_name="__main__")
    return env


class Deployment(unittest.TestCase):
    def test_templates(self):
        milvus, images = services("milvus"), services("minio")
        self.assertEqual(set(milvus), {"etcd", "storage", "milvus", "attu"})
        self.assertEqual(set(images), {"minio", "initialize"})
        for service in (milvus["storage"], milvus["etcd"], images["initialize"]):
            self.assertNotIn("ports", service)
            self.assertNotEqual(service.get("network_mode"), "host")
        self.assertIn("127.0.0.1:9091:9091", milvus["milvus"]["ports"])
        self.assertEqual(milvus["storage"]["pull_policy"], "never")
        self.assertEqual(milvus["storage"]["image"], images["minio"]["image"])
        self.assertEqual(images["initialize"]["profiles"], ["setup"])
        self.assertIn("./initialize.py:/setup/initialize.py:ro", images["initialize"]["volumes"])
        for service in (*milvus.values(), images["minio"]):
            self.assertEqual(service["restart"], "unless-stopped")
            self.assertTrue(service["healthcheck"]["test"])
            self.assertNotIn("latest", service["image"])
        for role in ("minio", "initialize"):
            env = images[role]["environment"]
            for account in (("ROOT", "APP") if role == "initialize" else ("ROOT",)):
                for field in ("USER", "PASSWORD"):
                    name = f"MINIO_{account}_{field}"
                    self.assertTrue(env[name] == "$" + f"{{{name}:?required}}")

    def test_anonymous_must_be_explicitly_rejected(self):
        for code in (401, 403, 1800, 0, 500):
            with self.subTest(code=code), patch("urllib.request.build_opener") as opener:
                page = MagicMock()
                page.__enter__.return_value.status = 200
                request = opener.return_value.open
                request.side_effect = [io.BytesIO(b'{"code":0,"data":[]}'),
                                       io.BytesIO(json.dumps({"code": code}).encode()), page]
                if code in (401, 403, 1800):
                    verify_api(secrets.token_hex(16))
                    self.assertEqual(request.call_count, 3)
                else:
                    with self.assertRaisesRegex(RuntimeError, "anonymous"):
                        verify_api(secrets.token_hex(16))
                    self.assertEqual(request.call_count, 2)
                first, second = request.call_args_list[:2]
                self.assertTrue(first.args[0].has_header("Authorization"))
                self.assertFalse(second.args[0].has_header("Authorization"))

    def test_private_bucket_and_idempotent_policy(self):
        bucket = services("minio")["initialize"]["environment"]["MINIO_BUCKET"]
        self.assertEqual(bucket, "zhanggui-images")
        for exists in (False, True):
            with self.subTest(exists=exists), patch("minio.Minio") as sdk, patch("minio.MinioAdmin") as admin:
                store, users = sdk.return_value, admin.return_value
                store.bucket_exists.return_value = exists
                store.get_bucket_policy.side_effect = policy_error("NoSuchBucketPolicy", 404)
                users.user_info.return_value = json.dumps({"policyName": bucket + "-app" if exists else ""})
                env = initialize()
                store.get_bucket_policy.assert_called_once_with(bucket)
                store.set_bucket_policy.assert_not_called()
                store.delete_bucket_policy.assert_not_called()
                if exists:
                    store.make_bucket.assert_not_called()
                    users.attach_policy.assert_not_called()
                else:
                    store.make_bucket.assert_called_once_with(bucket)
                    users.attach_policy.assert_called_once_with([bucket + "-app"], user=env["MINIO_APP_USER"])
                users.policy_add.assert_called_once()
                policy = users.policy_add.call_args.kwargs["policy"]["Statement"]
                base = "arn:aws:s3:::" + bucket
                listing, objects = policy
                for rule in policy:
                    self.assertEqual(rule["Effect"], "Allow")
                self.assertEqual(listing["Resource"], [base])
                self.assertEqual(objects["Resource"], [base + "/zhanggui-images/*"])
                self.assertEqual(set(listing["Action"]),
                                 {"s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"})
                self.assertEqual(set(objects["Action"]), {"s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                                                         "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"})

    def test_public_or_unverified_bucket_stops_before_account_changes(self):
        allow = dict(Effect="Allow", Principal="*", Action="s3:GetObject",
                     Resource="arn:aws:s3:::zhanggui-images/*", Sid="private-marker")
        for response in (json.dumps({"Statement": [dict(allow, Effect="Deny"), allow]}),
                         json.dumps({"Statement": allow}), "private-marker", "{}", "null",
                         policy_error("AccessDenied", 403), policy_error("NoSuchBucket", 404),
                         policy_error("NoSuchBucketPolicy", 500), TimeoutError("private-marker")):
            with self.subTest(kind=type(response).__name__), patch("minio.Minio") as sdk, \
                    patch("minio.MinioAdmin") as admin, patch("sys.stdout", new_callable=io.StringIO) as output:
                store = sdk.return_value
                store.bucket_exists.return_value = True
                store.get_bucket_policy.side_effect = [response]
                with self.assertRaisesRegex(SystemExit, "bucket policy") as error:
                    initialize()
                self.assertNotIn("private-marker", str(error.exception) + output.getvalue())
                self.assertNotIn("MinIO initialized", output.getvalue())
                admin.assert_not_called()
                store.make_bucket.assert_not_called()
                store.set_bucket_policy.assert_not_called()
                store.delete_bucket_policy.assert_not_called()

    def test_deny_only_bucket_is_preserved(self):
        with patch("minio.Minio") as sdk, patch("minio.MinioAdmin") as admin:
            store = sdk.return_value
            store.bucket_exists.return_value = True
            store.get_bucket_policy.return_value = json.dumps({"Statement": [
                dict(Effect="Deny", Principal="*", Action="s3:GetObject", Resource="arn:aws:s3:::zhanggui-images/*")
            ]})
            admin.return_value.user_info.return_value = "{}"
            initialize()
            admin.return_value.user_add.assert_called_once()
            store.set_bucket_policy.assert_not_called()
            store.delete_bucket_policy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
