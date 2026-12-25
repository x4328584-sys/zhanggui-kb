"""最终答案与历史的图片边界；只接受浏览器可安全使用的链接。"""

from urllib.parse import urlsplit


def normalize_image_urls(value) -> list[str]:
    """兼容旧 images 对象列表，过滤协议/凭据/控制符，去重并限制公开输出。"""
    if not isinstance(value, list):
        raise ValueError("答案图片必须为列表")
    result, seen = [], set()
    for item in value:
        url = item if isinstance(item, str) else item.get("url") if isinstance(item, dict) else None
        if not isinstance(url, str):
            continue
        url = url.strip()
        if (not url or len(url) > 8192 or "\\" in url
                or any(ord(char) < 32 or ord(char) == 127 for char in url)):
            continue
        try:
            parsed = urlsplit(url)
            safe = (url.startswith("/") and not url.startswith("//") and not parsed.netloc) or (
                parsed.scheme in {"http", "https"} and bool(parsed.hostname)
                and not parsed.username and not parsed.password)
            parsed.port
        except ValueError:
            safe = False
        if safe and url not in seen:
            seen.add(url)
            result.append(url)
        if len(result) >= 50:
            break
    return result
