"""生成当前项目的云控制台安装命令；不使用 SSH，不打印凭据。"""

import base64
import gzip
import hashlib
import json
from pathlib import Path
import secrets
import textwrap
import uuid

from dotenv import dotenv_values, set_key


if __name__ == "__main__":
    deployment = Path(__file__).resolve().parent
    project = deployment.parents[1]
    local = project / ".local"
    local.mkdir(exist_ok=True)
    server_env = deployment / ".env"
    if not server_env.exists():
        generated = {
            "MINIO_ROOT_USER": "zhanggui-admin-" + secrets.token_hex(4),
            "MINIO_ROOT_PASSWORD": secrets.token_hex(32),
            "MINIO_APP_USER": "zhanggui-app",
            "MINIO_APP_PASSWORD": secrets.token_hex(32),
        }
        server_env.write_text("".join(f"{key}={value}\n" for key, value in generated.items()), encoding="utf-8")
    server = dotenv_values(server_env)
    if not all(server.get(key) for key in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD", "MINIO_APP_USER", "MINIO_APP_PASSWORD")):
        raise SystemExit("Deployment .env is incomplete; existing credentials were not replaced")
    app_env = project / ".env"
    before = dotenv_values(app_env)
    if before.get("MINIO_SECRET_KEY") and before["MINIO_SECRET_KEY"] != server["MINIO_APP_PASSWORD"]:
        raise SystemExit("Application already has different MinIO credentials; refusing to overwrite")
    updates = {
        "MINIO_ENDPOINT": "http://119.45.191.251:9000",
        "MINIO_ACCESS_KEY": server["MINIO_APP_USER"],
        "MINIO_SECRET_KEY": server["MINIO_APP_PASSWORD"],
        "MINIO_BUCKET": "zhanggui-images",
        "MINIO_PUBLIC_BASE_URL": "http://119.45.191.251:9000/zhanggui-images",
        "MINIO_IMAGE_PREFIX": "zhanggui-images",
        "MINIO_REGION": "us-east-1",
        "MINIO_URL_MODE": "presigned",
        "MINIO_URL_EXPIRY_DAYS": "7",
    }
    for key, value in updates.items():
        set_key(str(app_env), key, value, quote_mode="never")
    after = dotenv_values(app_env)
    for key in ("OPENAI_API_KEY", "MINERU_API_KEY"):
        assert before.get(key) == after.get(key)
    id_path = local / "minio-deployment-id"
    if not id_path.exists():
        id_path.write_text(uuid.uuid4().hex, encoding="ascii")
    file_names = ["Dockerfile", "compose.yaml", "initialize.py", ".dockerignore", ".env"]
    files = {name: (deployment / name).read_text(encoding="utf-8") for name in file_names}
    bundle = {"deployment_id": id_path.read_text(encoding="ascii"), "files": files}
    raw = json.dumps(bundle, ensure_ascii=False).encode("utf-8")
    checksum = hashlib.sha256(raw).hexdigest()
    encoded = base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii")
    command = "python3 - <<'MINIO_DEPLOY'\n" + textwrap.dedent('''\
        import base64, gzip, hashlib, json, os, subprocess
        from pathlib import Path
        payload = """
        ''')
    command += "\n".join(textwrap.wrap(encoded, 100)) + '\n"""\n'
    command += f"expected_sha256 = '{checksum}'\n"
    command += textwrap.dedent('''\
        raw = gzip.decompress(base64.b64decode(payload))
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise SystemExit("Copied command is incomplete or changed")
        bundle = json.loads(raw)
        target = Path('/home/ubuntu/zhanggui-minio')
        if target.resolve() != target:
            raise SystemExit("Unexpected deployment path")
        marker = target / '.deployment-id'
        if target.exists() and any(target.iterdir()):
            if not marker.is_file() or marker.read_text() != bundle['deployment_id']:
                raise SystemExit("Existing directory belongs to another deployment; nothing overwritten")
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        allowed = {'Dockerfile', 'compose.yaml', 'initialize.py', '.dockerignore', '.env'}
        if set(bundle['files']) != allowed:
            raise SystemExit("Unexpected deployment contents")
        if (target / '.env').exists() and (target / '.env').read_text() != bundle['files']['.env']:
            raise SystemExit("Server credentials changed; refusing to overwrite")
        marker.write_text(bundle['deployment_id'])
        for name, content in bundle['files'].items():
            file = target / name
            file.write_text(content, encoding='utf-8')
            os.chmod(file, 0o600 if name == '.env' else 0o644)
        compose = ['sudo', 'docker', 'compose', '--project-directory', str(target),
                   '--env-file', str(target / '.env'), '-f', str(target / 'compose.yaml')]
        subprocess.run(compose + ['config', '--quiet'], check=True)
        print('Building MinIO community source. First build may take several minutes.', flush=True)
        subprocess.run(compose + ['build', 'minio'], check=True)
        subprocess.run(compose + ['up', '-d', 'minio'], check=True)
        subprocess.run(compose + ['--profile', 'setup', 'run', '--rm', '--no-deps', 'initialize'], check=True)
        subprocess.run(compose + ['ps'], check=True)
        print('MinIO deployment and private bucket initialization completed.')
        print('API: http://119.45.191.251:9000')
        print('Console: http://119.45.191.251:9001')
        MINIO_DEPLOY
        ''')
    output = local / "install-minio-console.txt"
    output.write_text(command, encoding="utf-8", newline="\n")
    print("Prepared console command:", output)
    print("Application credentials configured. Server deployment still requires executing the command.")
