"""Milvus 部署包离线检查，不连接服务器，不读取项目真实凭据。"""

import base64
from copy import deepcopy
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import MagicMock, patch

import yaml
from dotenv import dotenv_values, set_key

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.milvus.prepare_console_bundle import prepare_bundle
from deploy.milvus.server_install import ensure_image, prepare_images, run_command, verify_api

check = TestCase()
passed = []
with tempfile.TemporaryDirectory(prefix="milvus_deploy_test_") as temporary:
    project = Path(temporary)
    destination = project / "deploy/milvus"
    destination.mkdir(parents=True)
    for name in ("compose.yaml", "server_install.py"):
        shutil.copyfile(ROOT / "deploy/milvus" / name, destination / name)
    (project / ".env").write_text("OPENAI_API_KEY=keep-test-key\nMINERU_API_KEY=keep-mineru\nMINIO_SECRET_KEY=keep-minio\n", encoding="utf-8")
    before = dotenv_values(project / ".env")
    output = prepare_bundle("129.211.164.73", project)
    command = output.read_text(encoding="utf-8")
    payload = command.split('payload = """\n', 1)[1].split('"""', 1)[0]
    raw = gzip.decompress(base64.b64decode(payload))
    check.assertIn(hashlib.sha256(raw).hexdigest(), command)
    bundle = json.loads(raw)
    compile(bundle["installer"], "server_install.py", "exec")
    compile(command.split("\n", 1)[1].rsplit("\nZHANGGUI_MILVUS_INSTALL", 1)[0], "console.py", "exec")
    after = dotenv_values(project / ".env")
    for key, value in before.items(): check.assertEqual(after[key], value)
    check.assertEqual(after["MILVUS_URI"], "http://129.211.164.73:19530")
    check.assertTrue(after["MILVUS_TOKEN"].startswith("root:"))
    check.assertNotEqual(after["MILVUS_TOKEN"], "root:Milvus")
    first = (project / ".local/milvus-deployment.json").read_bytes()
    prepare_bundle("129.211.164.73", project)
    check.assertEqual(first, (project / ".local/milvus-deployment.json").read_bytes())
    check.assertEqual(command, output.read_text(encoding="utf-8"))
    passed.append("安装器/复制命令语法/SHA256/随机凭据重用/原配置键保留")

    for bad in ("https://server", "1.2.3.999", "$(command)"):
        with check.assertRaises(ValueError): prepare_bundle(bad, project)
    set_key(str(project / ".env"), "MILVUS_TOKEN", "different:credential")
    protected = (project / ".env").read_bytes()
    with check.assertRaises(ValueError): prepare_bundle("129.211.164.73", project)
    check.assertEqual(protected, (project / ".env").read_bytes())
    passed.append("拒绝无效IP及覆盖其他部署凭据")

    spec = yaml.safe_load(bundle["files"]["compose.yaml"])
    services = spec["services"]
    check.assertEqual(set(services), {"etcd", "storage", "milvus", "attu"})
    check.assertNotIn("ports", services["storage"])
    check.assertEqual(services["storage"]["image"], "zhanggui-minio:community-7aac2a2")
    check.assertEqual(services["storage"]["pull_policy"], "never")
    check.assertEqual(services["storage"]["healthcheck"]["test"][1], "python")
    check.assertNotIn("ports", services["etcd"])
    check.assertEqual(services["attu"]["environment"]["MILVUS_URL"], "milvus:19530")
    check.assertIn("127.0.0.1:9091:9091", services["milvus"]["ports"])
    check.assertEqual(services["milvus"]["image"], "milvusdb/milvus:v2.6.17")
    for service in services.values():
        check.assertEqual(service["restart"], "unless-stopped")
        check.assertIn("healthcheck", service)
        check.assertNotIn("latest", service["image"])
    security = yaml.safe_load(bundle["files"]["user.yaml"])
    check.assertTrue(security["common"]["security"]["authorizationEnabled"])
    creds = json.loads(bundle["files"]["credentials.json"])
    check.assertEqual(security["common"]["security"]["defaultRootPassword"], creds["MILVUS_ROOT_PASSWORD"])
    check.assertEqual(security["minio"]["secretAccessKey"], creds["STORAGE_PASSWORD"])
    passed.append("版本固定/鉴权/四服务健康与重启/存储独立无9000端口冲突")

    if shutil.which("docker"):
        staged = project / "staged"
        staged.mkdir()
        for name, content in bundle["files"].items():
            (staged / name).write_text(content, encoding="utf-8")
        checked = subprocess.run(["docker", "compose", "--project-directory", str(staged), "--env-file", str(staged / ".env"),
                                  "-f", str(staged / "compose.yaml"), "config", "--quiet"], capture_output=True)
        check.assertEqual(checked.returncode, 0, "Docker Compose configuration validation failed")
        passed.append("本机Docker Compose实际语法验证通过（未启动本机容器）")

opener = MagicMock()
authorized = io.BytesIO(json.dumps({"code": 0, "data": []}).encode())
anonymous = io.BytesIO(json.dumps({"code": 1800}).encode())
page = MagicMock()
page.__enter__.return_value.status = 200
opener.open.side_effect = [authorized, anonymous, page]
with patch("deploy.milvus.server_install.urllib.request.build_opener", return_value=opener):
    verify_api("root:TEST-ONLY")
opener.open.side_effect = [io.BytesIO(b'{"code":0,"data":[]}'), io.BytesIO(b'{"code":0,"data":[]}')]
with patch("deploy.milvus.server_install.urllib.request.build_opener", return_value=opener):
    with check.assertRaisesRegex(RuntimeError, "anonymous"):
        verify_api("root:TEST-ONLY")
passed.append("鉴权通过+匿名拒绝+Attu检测/匿名可访问时不得报成功")

process = MagicMock()
process.__enter__.return_value = process
process.poll.return_value = 1
process.returncode = 1
with patch("deploy.milvus.server_install.subprocess.Popen", return_value=process):
    with check.assertRaises(RuntimeError): run_command(["ignored"], "test failure")
passed.append("部署命令非零退出明确失败")

with patch("deploy.milvus.server_install.subprocess.run", return_value=MagicMock(returncode=0)), \
     patch("deploy.milvus.server_install.run_command") as runner:
    ensure_image("local-image", ("remote-image",))
    runner.assert_not_called()
with patch("deploy.milvus.server_install.subprocess.run", return_value=MagicMock(returncode=1)), \
     patch("deploy.milvus.server_install.run_command") as runner:
    with check.assertRaisesRegex(RuntimeError, "local image missing"):
        ensure_image("local-image")
    runner.assert_not_called()
passed.append("已下载镜像直接复用/缺失本机MinIO明确失败且不猜测下载来源")

with patch("deploy.milvus.server_install.subprocess.run", return_value=MagicMock(returncode=1)), \
     patch("deploy.milvus.server_install.time.sleep") as sleeper, \
     patch("deploy.milvus.server_install.run_command", side_effect=[RuntimeError("timeout"), None, None, None]) as runner:
    ensure_image("target:v1", ("source-one:v1", "source-two:v1"))
    check.assertEqual(runner.call_args_list[0].args[0], ["sudo", "docker", "pull", "source-one:v1"])
    check.assertEqual(runner.call_args_list[1].args[0], ["sudo", "docker", "pull", "source-two:v1"])
    check.assertEqual(runner.call_args_list[2].args[0], ["sudo", "docker", "tag", "source-two:v1", "target:v1"])
    sleeper.assert_called_once_with(5)
with patch("deploy.milvus.server_install.subprocess.run", return_value=MagicMock(returncode=1)), \
     patch("deploy.milvus.server_install.time.sleep"), \
     patch("deploy.milvus.server_install.run_command", side_effect=RuntimeError("timeout")) as runner:
    with check.assertRaises(RuntimeError):
        ensure_image("target:v1", ("one", "two", "three"))
    check.assertEqual(runner.call_count, 3)
with patch("deploy.milvus.server_install.subprocess.run", return_value=MagicMock(returncode=1)), \
     patch("deploy.milvus.server_install.run_command", side_effect=[None, RuntimeError("tag failed")]) as runner:
    with check.assertRaises(RuntimeError):
        ensure_image("target:v1", ("other", "unused"))
    check.assertEqual(runner.call_count, 2)
passed.append("下载失败切换来源/成功标签保留原名称/来源耗尽与标签失败不伪报成功")

with patch("deploy.milvus.server_install.ensure_image") as ensure:
    prepare_images()
check.assertEqual(ensure.call_args_list[0].args, ("zhanggui-minio:community-7aac2a2",))
check.assertEqual(ensure.call_args_list[1].args[0], "quay.io/coreos/etcd:v3.5.25")
check.assertEqual(ensure.call_args_list[2].args[1][0], "mirror.ccs.tencentyun.com/milvusdb/milvus:v2.6.17")
check.assertEqual(ensure.call_args_list[3].args[1][0], "mirror.ccs.tencentyun.com/zilliz/attu:v2.6.3")
installer_source = (ROOT / "deploy/milvus/server_install.py").read_text(encoding="utf-8")
check.assertIn('"--pull", "never"', installer_source)
check.assertNotIn('compose + ["pull"]', installer_source)
check.assertNotIn('"restart", "docker"', installer_source)
passed.append("固定来源顺序/串行准备/启动不再访问仓库/不重启Docker")

for item in passed: print("PASS:", item)
print(f"通过 {len(passed)} 组部署离线检查；尚未在服务器安装。")
