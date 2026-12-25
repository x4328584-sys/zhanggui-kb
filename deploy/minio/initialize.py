"""在 Docker 私有网络中创建专用桶和受限应用账户，不开放匿名访问。"""

import json
import os
import time
import urllib.request

from minio import Minio, MinioAdmin
from minio.credentials import StaticProvider


if __name__ == "__main__":
    deadline = time.monotonic() + 120
    while True:
        try:
            with urllib.request.urlopen("http://minio:9000/minio/health/ready", timeout=5):
                break
        except OSError:
            if time.monotonic() >= deadline:
                raise SystemExit("MinIO did not become ready within 120 seconds")
            time.sleep(2)
    root_user = os.environ["MINIO_ROOT_USER"]
    root_password = os.environ["MINIO_ROOT_PASSWORD"]
    bucket = os.environ["MINIO_BUCKET"]
    client = Minio("minio:9000", access_key=root_user, secret_key=root_password,
                   secure=False, region="us-east-1")
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket)
    admin = MinioAdmin(endpoint="minio:9000", credentials=StaticProvider(root_user, root_password),
                       secure=False, region="us-east-1")
    policy_name = "zhanggui-images-app"
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {"Effect": "Allow", "Action": ["s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"],
             "Resource": [f"arn:aws:s3:::{bucket}"]},
            {"Effect": "Allow", "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject",
                                              "s3:AbortMultipartUpload", "s3:ListMultipartUploadParts"],
             "Resource": [f"arn:aws:s3:::{bucket}/zhanggui-images/*"]},
        ],
    }
    admin.policy_add(policy_name, policy=policy)
    admin.user_add(os.environ["MINIO_APP_USER"], os.environ["MINIO_APP_PASSWORD"])
    user_info = json.loads(admin.user_info(os.environ["MINIO_APP_USER"]))
    attached = [name.strip() for name in user_info.get("policyName", "").split(",")]
    if policy_name not in attached:
        admin.attach_policy([policy_name], user=os.environ["MINIO_APP_USER"])
    print("MinIO initialized: private bucket and restricted application account are ready.")
