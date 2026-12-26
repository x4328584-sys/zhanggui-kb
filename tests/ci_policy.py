"""敏感信息与人工复核范围。日志只输出安全路径、行号和固定规则标签。"""
from hashlib import sha256
from itertools import chain
import os
from pathlib import Path
import re
import unicodedata

import ci_git


# 仅放行已核对的假签名和拒绝带用户信息的 HTTP 地址的反例。文件、行内容任一变化即重查。
SAMPLE_SIGNATURES = {
    "tests/check_cvm_recovery.py": "84c993602aae9db33c4d8aa93076c57f516b567abc5c9f67324ef047a66ed9b1",
    "tests/check_items.py": "c8e296797244436a2078d8a4eb33781a49d4614844613988316f22ed964ef7d7",
    "tests/check_logging.py": "8f3c327797a031ad92b5af493281a9e1778ff0346d9ca75af4048563cf600f8b",
}
SAMPLE_USERINFO = {
    "tests/check_answer_llm.py": ("0caf0bb3d03e44ebef12564f8ebae6256f689a0aeab5c9d3b60f621f59639ae5",),
    "tests/check_answer_transport.py": ("e060be775e271545289b374121ca587f257bb11022be519ec38ff8e9b29784ec",),
    "tests/check_image_url_refresh.py": (
        "d8acab1f4487f58043a4fc578232610c524c5700651365631b99283ecd574b49",
        "270c8eea02497fbdd40aa8f0872da233f33946d4e1c61a31f65b814292cee77f",
    ),
    "tests/check_items.py": ("8b773a5f45c6d785948eca5941475392812a6312e4fbac482dc1ca845f5f9c16",),
    "tests/check_web_search_mcp.py": (
        "04d8a95ff531a2102ac2c81980a24acfd207f16078f17d3f34f87ff91241b184",
        "fb5708b59c23eede57a120dc7bc0c1014b4ea511e2ca3335e904dec21f165689",
    ),
}
KEY = re.compile(
    rb"(?<![A-Za-z0-9])(?:sk-[\w-]{16,}|gh[pousr]_[\w]{20,}|github_pat_[\w]{20,}|"
    rb"(?:AKIA|ASIA)[A-Z0-9]{16}|LTAI[A-Za-z0-9]{12,}|AIza[\w-]{30,}|hf_[A-Za-z0-9]{24,}|"
    rb"xox[baprs]-[\w-]{16,})"
)
RULES = {
    "private-key": re.compile(rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "signed-url": re.compile(rb"""(?i)x-amz-signature(?:=|%3d)[^&\s'"<>\\]+"""),
    "database-uri": re.compile(
        rb"""(?i)(?:mongodb(?:\+srv)?|milvus(?:\+https?)?|https?|tcp|grpc)://"""
        rb"""[^\s:/@]+:(?!\$\{[\w.-]+\}@)[^\s/@{}'"]+@"""
    ),
    "api-key": KEY,
}
PROTECTED = {
    "tests/offline_checks.json", "tests/offline_guard.py",
    "tests/offline_job.py", "tests/run_offline_checks.py", "tests/check_offline_runner.py",
    "tests/check_aicr.py",
}


def display(name):
    if (not re.fullmatch(r"[\w./() +-]{1,220}", name) or KEY.search(name.encode())
            or any(unicodedata.category(c).startswith("C") for c in name)):
        return "path-" + sha256(name.encode()).hexdigest()[:12]
    return name


def protected_path(name):
    return (name.rsplit("/", 1)[-1] in ("AGENTS.md", ".gitignore", ".gitattributes") or name in PROTECTED
            or name.startswith((".github/workflows/", ".agents/skills/aicr/", ".githooks/", "tests/ci_"))
            or (name.startswith("requirements") and name.endswith(".txt")))


def protected(names):
    hits = sorted({display(n) for n in names if protected_path(n)})
    if hits:
        heading = "🔴 P0 人工复核 · 受保护文件发生变更"
        print("::warning::" + heading)
        details = "\n".join("- " + n for n in hits)
        print(details)
        if path := os.getenv("GITHUB_STEP_SUMMARY"):
            with Path(path).open("a", encoding="utf-8") as out:
                print(f"### {heading}\n\n请复核准入、断言、权限与脱敏范围。\n\n{details}\n", file=out)
    print(f"Protected files changed: {len(hits)}")
    return 0


def findings(name, raw):
    parts = name.casefold().replace("\\", "/").split("/")
    if any(p in (".local", ".env") or (p.startswith(".env.") and p != ".env.example") for p in parts):
        yield 0, "private-path"
    if parts[-1].endswith((".pfx", ".p12", ".key", ".pem")) or parts[-1] in ("id_rsa", "id_ed25519"):
        yield 0, "key-file"
    # 同样识别 UTF-16 / UTF-32 中的 ASCII 标记，二进制文件不按后缀豁免。
    for number, line in enumerate(raw.replace(b"\0", b"").splitlines(), 1):
        for rule, pattern in RULES.items():
            if not pattern.search(line):
                continue
            digest = sha256(line.strip()).hexdigest()
            if rule == "signed-url" and SAMPLE_SIGNATURES.get(name) == digest:
                continue
            if rule == "database-uri" and digest in SAMPLE_USERINFO.get(name, ()):
                continue
            yield number, rule


def secrets(staged=False, base=None):
    entries = ci_git.index_entries(staged)
    if base:
        entries = chain(entries, ci_git.revisions(base))
    total = errors = 0
    for name, raw in ci_git.blobs(entries):
        total += 1
        for line, code in findings(name, raw):
            errors += 1
            if errors <= 30:
                print(f"{display(name)}:{line} [{code}]")
    print(f"Secret scan: {total} file versions, {errors} findings")
    return int(errors > 0 or (not staged and not total))
