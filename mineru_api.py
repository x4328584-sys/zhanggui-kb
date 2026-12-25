"""自部署 MinerU 4.x V1 客户端，仅用于前两个节点的 PDF 解析。"""

import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import tempfile
import time
from urllib.parse import quote, urljoin, urlsplit
import zipfile

import requests
from workflow_logging import logger, log_step


def api_request(
    session: requests.Session,
    base_url: str,
    method: str,
    target: str,
    *,
    timeout_seconds: float = 60,
    **kwargs,
) -> requests.Response:
    """请求自部署服务；拒绝跨源地址与重定向，避免上传或密钥流向其他服务。"""
    base = urlsplit(base_url)
    url = urljoin(base_url.rstrip("/") + "/", target)
    destination = urlsplit(url)
    base_origin = (base.scheme, base.hostname, base.port or (443 if base.scheme == "https" else 80))
    destination_origin = (
        destination.scheme, destination.hostname,
        destination.port or (443 if destination.scheme == "https" else 80),
    )
    if (
        base.scheme not in {"http", "https"} or not base.hostname
        or base.username or base.password or base.query or base.fragment
        or destination.username or destination.password
        or destination_origin != base_origin
    ):
        raise ValueError("MinerU API 地址无效或返回了非本服务的地址")
    try:
        response = session.request(
            method, url, timeout=(min(10, timeout_seconds), timeout_seconds),
            allow_redirects=False, **kwargs,
        )
        if not 200 <= response.status_code < 300:
            status = response.status_code
            response.close()
            raise RuntimeError(f"MinerU API 请求失败：HTTP {status}，接口 {destination.path}")
        return response
    except requests.RequestException as exc:
        raise RuntimeError(
            f"无法完成 MinerU 请求（{type(exc).__name__}），请检查 API 地址、服务状态及端口访问规则"
        ) from exc


@log_step
def upload_pdf(session: requests.Session, base_url: str, source: Path) -> str:
    """创建上传、传输 PDF、完成上传，返回服务端 file_id。"""
    logger.info("[upload_pdf] 准备校验与上传 | 字节数=%d", source.stat().st_size)
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with api_request(session, base_url, "POST", "/v1/uploads", json={
        "filename": source.name, "bytes": source.stat().st_size,
        "mime_type": "application/pdf", "purpose": "parse", "sha256sum": digest,
    }) as response:
        upload = response.json()
    if upload.get("status") == "pending":
        logger.info("[upload_pdf] 传输 PDF 文件")
        upload_id = upload.get("id")
        upload_url = upload.get("upload_url")
        if not isinstance(upload_id, str) or not upload_id or not isinstance(upload_url, str) or not upload_url:
            raise RuntimeError("MinerU 未返回有效上传编号或地址")
        if upload.get("upload_method", "PUT") != "PUT":
            raise RuntimeError("MinerU 返回了不支持的上传方式")
        with source.open("rb") as stream:
            with api_request(
                session, base_url, "PUT", upload_url, data=stream,
                headers=upload.get("upload_headers", {}), timeout_seconds=300,
            ):
                pass
        with api_request(
            session, base_url, "POST", f"/v1/uploads/{quote(upload_id, safe='')}/complete",
        ) as response:
            upload = response.json()
    if upload.get("status") != "completed":
        raise RuntimeError("MinerU 文件上传未完成")
    file_id = upload.get("file", {}).get("id")
    if not isinstance(file_id, str) or not file_id:
        raise RuntimeError("MinerU 未返回有效文件编号")
    return file_id


@log_step
def wait_for_job(
    session: requests.Session,
    base_url: str,
    job: dict,
    run_dir: Path,
    timeout_seconds: float,
) -> dict:
    """保存任务状态并有限等待；只有完整成功才返回。"""
    job_id = job.get("job_id")
    if not isinstance(job_id, str) or not job_id:
        raise RuntimeError("MinerU 未返回有效任务编号")
    deadline = time.monotonic() + timeout_seconds
    previous_status = None
    last_report = time.monotonic()
    started = last_report
    while True:
        (run_dir / "job.json").write_text(
            json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        status = job.get("status")
        now = time.monotonic()
        if status != previous_status or now - last_report >= 30:
            safe_status = status if status in {"queued", "running", "completed", "partial", "failed", "canceled"} else "unknown"
            logger.info("[wait_for_job] 状态=%s | 已等待=%.1fs", safe_status, now - started)
            previous_status, last_report = status, now
        if status == "completed":
            return job
        if status in {"partial", "failed", "canceled"}:
            raise RuntimeError(f"MinerU 任务 {job_id} 状态为 {status}，详情：{run_dir / 'job.json'}")
        if status not in {"queued", "running"}:
            raise RuntimeError(f"MinerU 任务 {job_id} 返回了未知状态")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                f"MinerU 任务 {job_id} 等待超时；服务端任务未自动取消，状态记录：{run_dir / 'job.json'}"
            )
        time.sleep(min(2, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            continue
        with api_request(
            session, base_url, "GET", f"/v1/parse/jobs/{quote(job_id, safe='')}",
            timeout_seconds=min(60, remaining),
        ) as response:
            job = response.json()
        if job.get("job_id") != job_id:
            raise RuntimeError("MinerU 轮询返回了不一致的任务编号")


@log_step
def download_result(
    session: requests.Session, base_url: str, file_id: str, run_dir: Path,
) -> Path:
    """下载 ZIP 并检查后解压，保留 Markdown 与图片的相对目录。"""
    partial = run_dir / "result.zip.part"
    with api_request(
        session, base_url, "GET", f"/v1/files/{quote(file_id, safe='')}/content",
        stream=True, timeout_seconds=300,
    ) as response, partial.open("wb") as stream:
        received = 0
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            received += len(chunk)
            if received > 512 * 1024 * 1024:
                raise RuntimeError("解析结果 ZIP 超过 512 MiB 限制")
            stream.write(chunk)
    archive_path = partial.with_suffix("")
    partial.replace(archive_path)
    logger.info("[download_result] 下载完成 | 字节数=%d | 开始检查并解压", received)
    destination = run_dir / "document"
    destination.mkdir()
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        if len(members) > 10000 or sum(item.file_size for item in members) > 2 * 1024**3:
            raise RuntimeError("解析结果解压规模超过限制")
        seen = set()
        for item in members:
            name = item.filename
            parts = PurePosixPath(name).parts
            normalized = name.rstrip("/").casefold()
            if (
                name != item.orig_filename or not parts or name.startswith("/") or "\\" in name or ":" in name
                or ".." in parts or any(part.endswith((" ", ".")) for part in parts)
                or stat.S_ISLNK(item.external_attr >> 16) or normalized in seen
                or not (destination / name).resolve().is_relative_to(destination.resolve())
            ):
                raise RuntimeError("解析 ZIP 含不安全或重复路径")
            seen.add(normalized)
        for item in members:
            target = destination / item.filename
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
    markdown_files = [path for path in destination.rglob("*") if path.is_file() and path.suffix.lower() == ".md"]
    if len(markdown_files) != 1:
        raise RuntimeError("解析 ZIP 必须包含唯一的 Markdown 正文")
    logger.info("[download_result] 解压完成 | 条目数=%d | Markdown=%s", len(members), markdown_files[0])
    return markdown_files[0]


@log_step
def parse_remote_pdf(
    source: Path,
    output_dir: str | Path,
    *,
    api_url: str,
    api_key: str,
    tier: str = "basic",
    timeout_seconds: float = 1800,
) -> Path:
    """连接上传、提交、轮询、下载，返回本地 Markdown 文件路径。"""
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="pdf_", dir=root))
    try:
        with requests.Session() as session:
            session.trust_env = False
            if api_key:
                session.headers["Authorization"] = f"Bearer {api_key}"
            file_id = upload_pdf(session, api_url, source)
            logger.info("[parse_remote_pdf] 文件已上传 | 提交全文解析任务")
            with api_request(session, api_url, "POST", "/v1/parse/jobs", json={
                "files": [{"source": {"type": "file_id", "file_id": file_id}, "page_range": "all"}],
                "tier": tier, "output_formats": ["zip"],
            }) as response:
                job = response.json()
            job = wait_for_job(session, api_url, job, run_dir, timeout_seconds)
            files = job.get("files", [])
            if len(files) != 1 or files[0].get("status") != "completed":
                raise RuntimeError("MinerU 未返回单个完整 PDF 结果")
            result_id = files[0].get("output_files", {}).get("zip", {}).get("file_id")
            if not isinstance(result_id, str) or not result_id:
                raise RuntimeError("MinerU 未返回 ZIP 产物编号")
            return download_result(session, api_url, result_id, run_dir)
    except (requests.RequestException, zipfile.BadZipFile, KeyError, TypeError, AttributeError, ValueError) as exc:
        raise RuntimeError(f"MinerU 返回了无法使用的响应或产物（{type(exc).__name__}），检查：{run_dir}") from exc
