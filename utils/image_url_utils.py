"""将可信导入图片的对象标识转为当前 MinIO 地址；不请求旧地址。"""

from dataclasses import dataclass, field
from datetime import timedelta
from functools import lru_cache
import os
import re
from urllib.parse import quote, unquote, urlsplit

from minio import Minio

from workflow_logging import logger, log_step


def _parse_base(value: str):
    """解析配置的可信桶地址，禁止凭据、查询串和非HTTP协议。"""
    parts = urlsplit(value)
    if (parts.scheme not in {"http", "https"} or not parts.hostname
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or "\\" in value
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError("图片服务地址配置无效")
    origin = (parts.scheme, parts.hostname.lower(), parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80))
    path = unquote(parts.path).rstrip("/")
    if "%" in path or any(segment in {".", ".."} for segment in path.split("/")):
        raise ValueError("图片服务路径配置无效")
    return origin, path


@dataclass(frozen=True)
class ImageLinkConfig:
    endpoint: str
    bucket: str
    prefix: str
    public_base: str
    trusted_bases: tuple[str, ...]
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    region: str = "us-east-1"
    mode: str = "presigned"
    expiry_days: int = 7


def load_image_link_config(environ=None) -> ImageLinkConfig | None:
    """仅加载对象存储配置，不依赖视觉模型，也不建立网络连接。"""
    env = os.environ if environ is None else environ
    endpoint = env.get("MINIO_ENDPOINT", "").strip().rstrip("/")
    bucket = env.get("MINIO_BUCKET", "").strip()
    if not endpoint or not bucket:
        return None
    if _parse_base(endpoint)[1] or not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
        raise ValueError("图片存储端点或桶配置无效")
    prefix = env.get("MINIO_IMAGE_PREFIX", "zhanggui-images").strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", prefix):
        raise ValueError("图片存储目录配置无效")
    current_base = endpoint + "/" + bucket
    public_base = env.get("MINIO_PUBLIC_BASE_URL", "").strip().rstrip("/") or current_base
    legacy = [v.strip().rstrip("/") for v in env.get("MINIO_LEGACY_PUBLIC_BASE_URLS", "").split(",") if v.strip()]
    if len(legacy) > 32:
        raise ValueError("历史图片地址配置数量超限")
    bases = tuple(dict.fromkeys([current_base, public_base, *legacy]))
    for base in bases:
        _parse_base(base)
    mode = env.get("MINIO_URL_MODE", "presigned").strip()
    days = int(env.get("MINIO_URL_EXPIRY_DAYS", "7"))
    region = env.get("MINIO_REGION", "us-east-1").strip()
    access = env.get("MINIO_ACCESS_KEY", "").strip()
    secret = env.get("MINIO_SECRET_KEY", "").strip()
    if (mode not in {"presigned", "public"} or not 1 <= days <= 7
            or not re.fullmatch(r"[A-Za-z0-9-]{1,64}", region)
            or (mode == "presigned" and (not access or not secret))):
        raise ValueError("图片签名配置无效")
    return ImageLinkConfig(endpoint, bucket, prefix, public_base, bases, access, secret, region, mode, days)


def minio_image_object_name(url: str, config: ImageLinkConfig) -> str | None:
    """仅识别允许地址下由导入流程生成的哈希图片路径，排除原文件等对象。"""
    if (not isinstance(url, str) or len(url) > 8192 or "\\" in url
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None or parts.fragment or "%" in parts.path):
            return None
        origin = (parts.scheme, parts.hostname.lower(), parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80))
        path = unquote(parts.path)
        for base in config.trusted_bases:
            base_origin, base_path = _parse_base(base)
            if origin != base_origin or not path.startswith(base_path + "/"):
                continue
            name = path[len(base_path) + 1:]
            # 与 process_images 的 prefix/document_hash/run_uuid/sha256.ext 契约一致。
            pattern = re.escape(config.prefix) + r"/[a-f0-9]{24}/[a-f0-9]{32}/[a-f0-9]{64}\.(?:jpg|jpeg|png|gif|webp|bmp)"
            if re.fullmatch(pattern, name):
                return name
    except (ValueError, TypeError):
        return None
    return None


@lru_cache(maxsize=4)
def _signing_client(config: ImageLinkConfig) -> Minio:
    """缓存签名器；显式 region 避免签名时请求桶位置。"""
    endpoint = urlsplit(config.endpoint)
    return Minio(endpoint.netloc, access_key=config.access_key, secret_key=config.secret_key,
                 secure=endpoint.scheme == "https", region=config.region)


@log_step
def refresh_minio_image_urls(urls: list[str], *, config: ImageLinkConfig | None = None) -> list[str]:
    """复制并更新可信图片链接，外网图片/站内路径原样保留，失败不阻断答案。"""
    if not isinstance(urls, list) or any(not isinstance(url, str) for url in urls):
        raise ValueError("待刷新图片地址必须为字符串列表")
    if not urls:
        return []
    try:
        config = config or load_image_link_config()
    except Exception as error:
        logger.warning("[refresh_minio_image_urls] 保留原链接 | 异常类型=%s | 位置=load_image_link_config", type(error).__name__)
        return list(urls)
    if config is None:
        logger.debug("[refresh_minio_image_urls] 未配置对象存储 | 图片数=%d", len(urls))
        return list(urls)
    result, refreshed, failed = [], 0, 0
    for url in urls:
        name = minio_image_object_name(url, config)
        value = url
        if name is not None:
            try:
                if config.mode == "presigned":
                    value = _signing_client(config).presigned_get_object(
                        config.bucket, name, expires=timedelta(days=config.expiry_days))
                else:
                    value = config.public_base + "/" + quote(name, safe="/")
                refreshed += 1
            except Exception as error:
                failed += 1
                logger.warning("[refresh_minio_image_urls] 保留原链接 | 异常类型=%s | 位置=presigned_get_object", type(error).__name__)
        if value not in result:
            result.append(value)
    logger.info("[refresh_minio_image_urls] 输入数=%d | 更新数=%d | 失败数=%d | 输出数=%d", len(urls), refreshed, failed, len(result))
    return result
