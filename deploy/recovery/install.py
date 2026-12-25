"""Ubuntu 24.04 / 腾讯云自动化助手 Linux 作业。只接纳指定新实例。"""
import base64
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time

from settings import values

BASE = Path("/opt/zhanggui-recovery")
SRC = Path(__file__).resolve().parent
GIB = 1024**3


def run(args, timeout=300, /, **options):
    start = time.monotonic()
    print("[INFO]", args[0], args[1], "start", flush=True)
    subprocess.run(args, timeout=timeout, check=True, **options)
    print("[INFO] elapsed", int(time.monotonic()-start), "s", flush=True)


def guard(instance):
    if not re.fullmatch(r"ins-[a-z0-9]{8,20}", instance):
        raise RuntimeError("Missing CVM instance identifier")
    if instance == "ins-6y5r8dzc" or Path("/var/lib/cloud/data/instance-id").read_text().strip() != instance:
        raise RuntimeError("Wrong CVM instance")
    if (os.getuid() or platform.machine() != "x86_64" or os.cpu_count() < 8
        or int(Path("/proc/meminfo").read_text().split()[1]) < 28 * 1024**2
        or platform.freedesktop_os_release().get("VERSION_ID") != "24.04"
        or "avx" not in Path("/proc/cpuinfo").read_text() or shutil.disk_usage("/").free < 18*GIB):
        raise RuntimeError("Unexpected operating environment")


def fixed(path, content):
    if path.is_symlink():
        raise RuntimeError("Unsafe file")
    if path.exists():
        if path.read_bytes() != content:
            raise RuntimeError("Existing configuration differs")
    else:
        with path.open("xb") as file:
            file.write(content)


def compose(folder, *args, timeout=360):
    run(["docker","compose","--project-directory", str(folder), "--env-file",
         str(folder/".env"),"-f",str(folder/"compose.yaml"), *args], timeout)


def bind_local(text):
    """仅收紧宿主机端口映射，保留容器网络内 etcd 等服务的监听地址。"""
    mapped = re.sub(r'(?<![\w./])0\.0\.0\.0:(?=\d+:\d+\b)', '127.0.0.1:', text)
    return mapped.replace(
        "MINIO_BROWSER_REDIRECT_URL: http://119.45.191.251:9001",
        "MINIO_BROWSER_REDIRECT_URL: http://127.0.0.1:9001")


def configure(name, files, env, deployment):
    path = Path("/home/ubuntu") / ("zhanggui-" + name)
    if path.is_symlink() or path.resolve() != path:
        raise RuntimeError("Unexpected deployment path")
    path.mkdir(mode=0o700, exist_ok=True)
    marker = path / ".deployment-id"
    if any(path.iterdir()) and not marker.exists():
        raise RuntimeError("Existing deployment")
    fixed(marker, deployment.encode())
    fixed(path/".env", "".join(k+"="+v+"\n" for k,v in env.items()).encode())
    for file in files:
        fixed(path/file, bind_local((SRC/name/file).read_text()).encode())
    if name == "minio":
        # Only this read-only bind mount is needed by container UID 10001.
        script = path/"initialize.py"
        print("[INFO] MinIO init script mode", oct(script.stat().st_mode & 0o777), flush=True)
        script.chmod(0o644)
    compose(path, "config", "--quiet")
    return path


def components(instance, seed, admin):
    sys.path.insert(0, str(SRC/"milvus"))
    import server_install as vectors
    import importlib.util
    spec = importlib.util.spec_from_file_location("mongo_setup", SRC/"mongodb/server_install.py")
    mongo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mongo)
    credentials = values(seed)
    identity = instance + "-" + hashlib.sha256(seed).hexdigest()[:16]
    mongo_env = ("MONGO_INITDB_ROOT_USERNAME=mongo_admin\nMONGO_INITDB_ROOT_PASSWORD="
         +admin["mongo"]+"\nMONGO_APP_DATABASE=zhanggui\nMONGO_APP_USERNAME=zhanggui_app\n"
         "MONGO_APP_PASSWORD="+credentials["mongo"]+"\n")
    mongo_files = {f:bind_local((SRC/"mongodb"/f).read_text()) for f in ("compose.yaml","initialize.js")}
    mongo.install_bundle({"deployment_id":identity,"files":{**mongo_files,".env":mongo_env}})
    py = "python:3.12-slim-bookworm"
    go = "golang:1.27.2-bookworm"
    for ref in (py,go):
        vectors.ensure_image(ref, ("mirror.ccs.tencentyun.com/library/"+ref, ref))
    store = configure("minio", ["Dockerfile","compose.yaml","initialize.py",".dockerignore"],
          {"MINIO_ROOT_USER":"zg-admin","MINIO_ROOT_PASSWORD":admin["minio"],
           "MINIO_APP_USER":"zhanggui-app","MINIO_APP_PASSWORD":credentials["minio"]}, identity)
    compose(store, "build","--build-arg","GO_IMAGE="+go, "minio", timeout=2400)
    compose(store, "up","-d","--no-build","--wait","minio")
    print("[INFO] Initializing private bucket",flush=True)
    compose(store, "--profile","setup","run","--rm","--no-deps","initialize")
    print("[INFO] Private bucket initialized",flush=True)
    db = {"STORAGE_USER":"milvus-store","STORAGE_PASSWORD":admin["storage"]}
    user = ("common:\n  security:\n    authorizationEnabled: true\n    defaultRootPassword: "
            +json.dumps(credentials["milvus"])+"\nminio:\n  accessKeyID: milvus-store\n  secretAccessKey: "
            +json.dumps(admin["storage"])+"\n  bucketName: zhanggui-milvus\n  rootPath: files\nmq:\n  type: rocksmq\n")
    db_files = {"compose.yaml":bind_local((SRC/"milvus/compose.yaml").read_text()), "user.yaml":user,
                ".env":"".join(k+"="+v+"\n" for k,v in db.items()),
                "credentials.json":json.dumps({**db,"deployment_id":identity,
                                                "MILVUS_ROOT_PASSWORD":credentials["milvus"]})}
    vectors.install_bundle({"deployment_id":identity,"server_ip":"127.0.0.1","files":db_files})
    pdf = configure("mineru", ["Dockerfile","compose.yaml",".dockerignore"],
                    {"MINERU_API_KEY":credentials["mineru"]}, identity)
    compose(pdf,"build","mineru",timeout=2400)
    for action in ("download","verify"):
        compose(pdf,"run","--rm","--no-deps","mineru","mineru-kit","models",action,
                "--tier","basic","--small-backend","onnx",
                *(["--source","modelscope"] if action=="download" else []),timeout=2700)
    compose(pdf,"up","-d","--no-build","--wait","--wait-timeout","360",timeout=420)


def secure_channel(instance, seed):
    dest = BASE / "tls"
    dest.mkdir(mode=0o700,exist_ok=True)
    for file in ("channel.py","client.crt"):
        fixed(dest/file,(SRC/file).read_bytes())
    if not (dest/"server.crt").exists():
        run(["openssl","req","-x509","-newkey","rsa:3072","-nodes","-days","825",
             "-subj","/CN=zhanggui.internal","-addext","subjectAltName=DNS:zhanggui.internal",
             "-addext","extendedKeyUsage=serverAuth","-keyout",str(dest/"server.key"),
             "-out",str(dest/"server.crt")])
    unit = b"""[Unit]
Description=Zhanggui private application endpoints
After=network-online.target docker.service
[Service]
DynamicUser=yes
LoadCredential=server.key:/opt/zhanggui-recovery/tls/server.key
LoadCredential=server.crt:/opt/zhanggui-recovery/tls/server.crt
LoadCredential=client.crt:/opt/zhanggui-recovery/tls/client.crt
LoadCredential=channel.py:/opt/zhanggui-recovery/tls/channel.py
ExecStart=/usr/bin/python3 -I %d/channel.py
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
[Install]
WantedBy=multi-user.target
"""
    fixed(Path("/etc/systemd/system/zhanggui-channel.service"),unit)
    run(["systemctl","daemon-reload"])
    run(["systemctl","enable","--now","zhanggui-channel.service"])
    import socket
    for port in (18000, 19000, 19531, 27018):
        for attempt in range(12):
            try:
                with socket.create_connection(("127.0.0.1",port),timeout=2):
                    break
            except OSError:
                if attempt == 11:
                    raise
                time.sleep(1)
    cert = (dest/"server.crt").read_bytes()
    encrypted = subprocess.check_output(["openssl","pkeyutl","-encrypt","-pubin","-inkey",
        str(SRC/"receipt.pub"),"-pkeyopt","rsa_padding_mode:oaep","-pkeyopt","rsa_oaep_md:sha256",
        "-pkeyopt","rsa_mgf1_md:sha256"],input=seed+hashlib.sha256(cert).digest()+instance.encode())
    receipt = "ZG1."+base64.b64encode(cert).decode()+"."+base64.b64encode(encrypted).decode()
    (BASE/"receipt.txt").write_text(receipt)
    print("[INFO] Services ready. Encrypted receipt follows.", flush=True)
    print(receipt,flush=True)


def main(instance):
    guard(instance)
    os.umask(0o077)
    if BASE.is_symlink() or BASE.resolve()!=BASE:
        raise RuntimeError("Unexpected installation root")
    BASE.mkdir(mode=0o700,exist_ok=True)
    import fcntl
    with (BASE/"deploy.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        fixed(BASE/"owner",instance.encode()+hashlib.sha256((SRC/"client.crt").read_bytes()).digest())
        if not (BASE/"seed").exists():
            if any(Path("/home/ubuntu").glob("zhanggui-*")):
                raise RuntimeError("Existing installation")
            if shutil.which("docker"):
                for what in (["ps","-aq"], ["volume","ls","-q"]):
                    if subprocess.check_output(["docker",*what]).strip():
                        raise RuntimeError("Nonempty Docker host")
            fixed(BASE/"admin.json",json.dumps({n:secrets.token_hex(24) for n in
                                               ("mongo","minio","storage")}).encode())
            fixed(BASE/"seed",secrets.token_bytes(32))
        seed = (BASE/"seed").read_bytes()
        admin = json.loads((BASE/"admin.json").read_text())
        if not shutil.which("docker") or subprocess.run(["docker","compose","version"]).returncode:
            os.environ["DEBIAN_FRONTEND"]="noninteractive"
            run(["apt-get","-o","DPkg::Lock::Timeout=240","update"],600)
            run(["apt-get","-o","DPkg::Lock::Timeout=240","install","-y",
                 "docker.io","docker-compose-v2","openssl","ca-certificates"],1200)
        run(["systemctl","enable","--now","docker"])
        components(instance, seed, admin)
        secure_channel(instance, seed)


if __name__=="__main__":
    try:
        main(sys.argv[1])
    except Exception as err:
        import traceback
        print("[ERROR]",type(err).__name__,[(Path(f.filename).name,f.lineno)
              for f in traceback.extract_tb(err.__traceback__)],flush=True)
        raise SystemExit(1)
