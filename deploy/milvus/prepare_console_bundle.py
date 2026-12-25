"""生成带校验和的 Ubuntu 安装命令、随机凭据及本机 API 配置。"""

import argparse
import base64
import gzip
import hashlib
import ipaddress
import json
from pathlib import Path
import secrets
import sys
import textwrap
import uuid

from dotenv import dotenv_values, set_key

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT))
from workflow_logging import configure_logging, log_step, logger


@log_step
def prepare_bundle(server_ip: str, project: Path = PROJECT) -> Path:
    """沿用已生成凭据，保护既有.env键，输出本地可复制命令但不执行服务器操作。"""
    server_ip = str(ipaddress.IPv4Address(server_ip))
    local = project / ".local"
    local.mkdir(exist_ok=True)
    secrets_path = local / "milvus-deployment.json"
    if not secrets_path.exists():
        credentials = {"deployment_id": uuid.uuid4().hex, "MILVUS_ROOT_PASSWORD": secrets.token_hex(24),
                       "STORAGE_USER": "milvus-" + secrets.token_hex(4), "STORAGE_PASSWORD": secrets.token_hex(24)}
        with secrets_path.open("x", encoding="utf-8") as stream:
            json.dump(credentials, stream, indent=2)
    credentials = json.loads(secrets_path.read_text(encoding="utf-8"))
    if set(credentials) != {"deployment_id", "MILVUS_ROOT_PASSWORD", "STORAGE_USER", "STORAGE_PASSWORD"} or not all(
            isinstance(value, str) and value and all(char.isalnum() or char == '-' for char in value)
            for value in credentials.values()):
        raise ValueError("Existing deployment credentials are invalid; nothing rotated")
    token = "root:" + credentials["MILVUS_ROOT_PASSWORD"]
    before = dotenv_values(project / ".env")
    if before.get("MILVUS_TOKEN") and before["MILVUS_TOKEN"] != token:
        raise ValueError("Existing MILVUS_TOKEN belongs to another deployment; not replaced")
    deployment = project / "deploy/milvus"
    compose = (deployment / "compose.yaml").read_text(encoding="utf-8")
    user_config = (
        'common:\n  security:\n    authorizationEnabled: true\n    defaultRootPassword: '
        + json.dumps(credentials["MILVUS_ROOT_PASSWORD"]) + '\n'
        + 'minio:\n  accessKeyID: ' + json.dumps(credentials["STORAGE_USER"])
        + '\n  secretAccessKey: ' + json.dumps(credentials["STORAGE_PASSWORD"])
        + '\n  bucketName: zhanggui-milvus\n  rootPath: files\n'
        + 'mq:\n  type: rocksmq\n'
    )
    files = {"compose.yaml": compose, "user.yaml": user_config,
             ".env": "".join(key + '=' + credentials[key] + '\n' for key in ("STORAGE_USER", "STORAGE_PASSWORD")),
             "credentials.json": json.dumps(credentials, indent=2)}
    bundle = {"deployment_id": credentials["deployment_id"], "server_ip": server_ip, "files": files,
              "installer": (deployment / "server_install.py").read_text(encoding="utf-8")}
    raw = json.dumps(bundle, ensure_ascii=False).encode()
    payload = base64.b64encode(gzip.compress(raw, mtime=0)).decode()
    command = "python3 - <<'ZHANGGUI_MILVUS_INSTALL'\nimport base64,gzip,hashlib,json,traceback\n"
    command += 'payload = """\n' + '\n'.join(textwrap.wrap(payload, 100)) + '\n"""\n'
    command += "raw = gzip.decompress(base64.b64decode(payload))\n"
    command += f"assert hashlib.sha256(raw).hexdigest() == '{hashlib.sha256(raw).hexdigest()}', 'Incomplete installation command'\n"
    command += "bundle = json.loads(raw)\nnamespace = {}\nexec(compile(bundle['installer'], 'server_install.py', 'exec'), namespace)\n"
    command += "try:\n    namespace['install_bundle'](bundle)\nexcept Exception as error:\n"
    command += "    positions = ' -> '.join(f'{f.name}:{f.lineno}' for f in traceback.extract_tb(error.__traceback__))\n"
    command += "    print('[ERROR] Installation failed:', type(error).__name__, positions)\n    raise SystemExit(1)\nZHANGGUI_MILVUS_INSTALL\n"
    output = local / "install-milvus-console.txt"
    output.write_text(command, encoding="utf-8", newline="\n")
    updates = {"MILVUS_URI": "http://" + server_ip + ":19530", "MILVUS_TOKEN": token,
               "MILVUS_DATABASE": before.get("MILVUS_DATABASE") or "default",
               "MILVUS_COLLECTION": before.get("MILVUS_COLLECTION") or "zhanggui_items_bge_m3_v1"}
    for key, value in updates.items():
        set_key(str(project / ".env"), key, value, quote_mode="never")
    after = dotenv_values(project / ".env")
    if any(after.get(key) != value for key, value in before.items() if key not in updates):
        raise RuntimeError("Unexpected env changes")
    login = local / "milvus-login.txt"
    login.write_text("Attu: http://" + server_ip + ":3000\nMilvus address inside Attu: milvus:19530\n"
                     + "Username: root\nPassword: " + credentials["MILVUS_ROOT_PASSWORD"] + "\nDatabase: default\n", encoding="utf-8")
    logger.info("[prepare_bundle] 安装命令已生成 | 路径=%s | 服务端状态=尚未执行", output)
    return output


def main():
    """读取目标IP、配置安全日志、生成命令；只输出文件位置。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--server-ip", required=True)
    args = parser.parse_args()
    configure_logging(PROJECT / "outputs/deployment")
    print(prepare_bundle(args.server_ip))


if __name__ == "__main__":
    main()
