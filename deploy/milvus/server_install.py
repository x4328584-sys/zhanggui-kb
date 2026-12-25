"""Ubuntu 云终端安装入口：标准库即可执行，不使用 SSH 或修改其他服务。"""

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request


def run_command(arguments, label, timeout=900):
    """显示阶段及15秒进度；不回显可能包含凭据的命令参数。"""
    started = time.monotonic()
    print(f"[INFO] {label}: started", flush=True)
    with subprocess.Popen(arguments) as process:
        next_update = started + 15
        while process.poll() is None:
            now = time.monotonic()
            if now - started > timeout:
                process.kill()
                raise RuntimeError(f"{label}: timed out")
            if now >= next_update:
                print(f"[INFO] {label}: running ({int(now - started)}s)", flush=True)
                next_update = now + 15
            time.sleep(1)
        if process.returncode:
            raise RuntimeError(f"{label}: exit code {process.returncode}")
    print(f"[INFO] {label}: completed ({time.monotonic() - started:.1f}s)", flush=True)


def ensure_image(image, sources=()):
    """命中本机则跳过下载；按有限源列表逐次重试，不并发取消其他镜像。"""
    found = subprocess.run(["sudo", "docker", "image", "inspect", image],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if found.returncode == 0:
        print(f"[INFO] Image already available locally: {image}", flush=True)
        return
    if not sources:
        print(f"[ERROR] Required local image is missing: {image}. No existing service was changed.", flush=True)
        raise RuntimeError("Required local image missing")
    for attempt, source in enumerate(sources, 1):
        try:
            run_command(["sudo", "docker", "pull", source],
                        f"Download {image} [{attempt}/{len(sources)}] from {source}", 900)
        except RuntimeError:
            print(f"[WARNING] Image download failed: {image}; attempt {attempt}/{len(sources)}", flush=True)
            if attempt == len(sources):
                print("[ERROR] Registry downloads exhausted. Configuration and downloaded layers are preserved.", flush=True)
                raise
            time.sleep(5)
            continue
        if source != image:
            run_command(["sudo", "docker", "tag", source, image], f"Keep original image name {image}", 30)
        run_command(["sudo", "docker", "image", "inspect", "--format", "{{.Id}}", image],
                    f"Confirm downloaded image {image}", 30)
        return


def prepare_images():
    """复用项目现有MinIO镜像；其余镜像串行下载，Docker Hub优先腾讯云内网镜像源。"""
    ensure_image("zhanggui-minio:community-7aac2a2")
    ensure_image("quay.io/coreos/etcd:v3.5.25", ("quay.io/coreos/etcd:v3.5.25",) * 3)
    for image in ("milvusdb/milvus:v2.6.17", "zilliz/attu:v2.6.3"):
        ensure_image(image, ("mirror.ccs.tencentyun.com/" + image, image, "mirror.ccs.tencentyun.com/" + image))


def verify_api(token):
    """验证本机真实 REST 鉴权、匿名拒绝和 Attu 页面，不输出响应体。"""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    endpoint = "http://127.0.0.1:19530/v2/vectordb/collections/list"
    body = json.dumps({"dbName": "default"}).encode()
    authorized = urllib.request.Request(endpoint, data=body,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with opener.open(authorized, timeout=15) as response:
        data = json.load(response)
    if data.get("code") != 0 or not isinstance(data.get("data"), list):
        raise RuntimeError("Milvus authenticated REST check failed")
    anonymous = urllib.request.Request(endpoint, data=body, headers={"Content-Type": "application/json"})
    try:
        with opener.open(anonymous, timeout=15) as response:
            rejected = json.load(response).get("code") in (401, 403, 1800)
    except urllib.error.HTTPError as error:
        rejected = error.code in (401, 403)
    if not rejected:
        raise RuntimeError("Milvus anonymous access was not explicitly rejected")
    with opener.open("http://127.0.0.1:3000/", timeout=15) as response:
        if response.status != 200:
            raise RuntimeError("Attu page is not ready")
    print("[INFO] Milvus authenticated API, anonymous rejection and Attu: PASS", flush=True)


def install_bundle(bundle):
    """校验部署目录/凭据，检查主机资源，安装并验收当前独立 Compose 项目。"""
    target = Path("/home/ubuntu/zhanggui-milvus")
    if os.name != "posix" or target.resolve() != target:
        raise RuntimeError("Run this installer in the Ubuntu server terminal")
    allowed = {"compose.yaml", ".env", "user.yaml", "credentials.json"}
    if set(bundle["files"]) != allowed:
        raise RuntimeError("Unexpected deployment files")
    marker = target / ".deployment-id"
    existing = target.exists() and any(target.iterdir())
    if existing and (not marker.is_file() or marker.read_text() != bundle["deployment_id"]):
        raise RuntimeError("Existing directory belongs to another deployment; nothing overwritten")
    for name in allowed:
        file = target / name
        if file.is_symlink() or file.resolve().parent != target:
            raise RuntimeError("Unexpected deployment file path")
        if name != "compose.yaml" and file.exists() and file.read_text() != bundle["files"][name]:
            raise RuntimeError("Server credentials/config differ; refusing to overwrite")
    if "avx" not in Path("/proc/cpuinfo").read_text():
        raise RuntimeError("CPU must support AVX instructions")
    memory = {line.split(':')[0]: int(line.split()[1]) for line in Path('/proc/meminfo').read_text().splitlines()}
    if memory["MemAvailable"] < 8 * 1024 * 1024:
        raise RuntimeError("Need at least 8 GiB available memory; wait for current jobs to finish")
    if shutil.disk_usage(target.parent).free < 15 * 1024**3:
        raise RuntimeError("Need at least 15 GiB free disk for images and initial data")
    if not existing:
        for port in (19530, 9091, 3000):
            with socket.socket() as probe:
                probe.bind(("0.0.0.0", port))
    run_command(["sudo", "systemctl", "enable", "--now", "docker"], "Docker service", 60)
    run_command(["sudo", "docker", "compose", "version"], "Compose availability", 30)
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker.write_text(bundle["deployment_id"])
    previous = target / "compose.yaml"
    if previous.exists() and previous.read_text(encoding="utf-8") != bundle["files"]["compose.yaml"]:
        backup = target / ("compose.yaml.before-retry." + str(time.time_ns()) + ".bak")
        shutil.copy2(previous, backup)
        print("[INFO] Previous Compose configuration backed up: " + backup.name, flush=True)
    for name, content in bundle["files"].items():
        file = target / name
        file.write_text(content, encoding="utf-8")
        os.chmod(file, 0o600 if name != "compose.yaml" else 0o644)
    compose = ["sudo", "docker", "compose", "--project-directory", str(target),
               "--env-file", str(target / ".env"), "-f", str(target / "compose.yaml")]
    run_command(compose + ["config", "--quiet"], "Compose validation", 30)
    prepare_images()
    run_command(compose + ["up", "-d", "--pull", "never", "--wait", "--wait-timeout", "300"],
                "Start and wait for healthy services", 360)
    credentials = json.loads(bundle["files"]["credentials.json"])
    verify_api("root:" + credentials["MILVUS_ROOT_PASSWORD"])
    run_command(compose + ["ps"], "Container status", 30)
    print("[INFO] SERVER INSTALLATION COMPLETE. Public connectivity still needs client verification.", flush=True)
    print("Milvus API: http://" + bundle["server_ip"] + ":19530", flush=True)
    print("Attu: http://" + bundle["server_ip"] + ":3000", flush=True)
