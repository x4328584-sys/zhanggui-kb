"""增量 Python 诊断、仓库 Markdown 目标、独立环境的依赖核对。"""
from collections import Counter
from hashlib import sha256
from importlib import metadata
import json
from pathlib import Path
import posixpath
import re
import subprocess
import sys
import tomllib
from urllib.parse import unquote, urlsplit

import ci_git
from ci_policy import display


BASELINE = Path("tests/ci_link_baseline.toml")
LOCKS = {"ci": Path("requirements-ci.lock.txt"), "cuda": Path("requirements-win-cuda128.lock.txt")}


def link_targets(text, parser):
    for block in parser.parse(text):
        for token in block.children or ():
            if token.type in ("link_open", "image"):
                value = token.attrGet("href" if token.type == "link_open" else "src")
                url = urlsplit(value)
                if not (url.scheme or url.netloc or not url.path or url.path.startswith("/")):
                    yield block.map[0] + 1, unquote(url.path).replace("\\", "/")


def missing_links(files, read):
    from markdown_it import MarkdownIt

    parser = MarkdownIt("commonmark").enable("table")
    targets = files | {p.as_posix() for name in files for p in Path(name).parents}
    missing = {}
    total = 0
    for name in sorted(files):
        if not (name == "README.md" or name.split("/")[-1] == "AGENTS.md"
                or (name.startswith("docs/") and name.lower().endswith(".md"))):
            continue
        for line, path in link_targets(read(name), parser):
            total += 1
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), path))
            if target not in targets:
                # 同文件、同目标按出现次数匹配，不暴露本地路径或查询字符串。
                key = sha256(target.encode()).hexdigest()[:24]
                missing.setdefault(name, {}).setdefault(key, []).append(line)
    return total, missing


def link_errors(missing, allowed):
    for name, pairs in missing.items():
        for key, lines in pairs.items():
            count = allowed.get(name, {}).get(key, 0)
            if type(count) is not int or count < 0:
                raise ValueError
            for line in lines[count:]:
                yield name, line


def links():
    files = set(ci_git.paths(ci_git.git("ls-files", "-z")))
    files.difference_update(ci_git.paths(ci_git.git("ls-files", "-z", "--deleted")))

    def read(name):
        path = Path(name)
        if path.resolve() != path.absolute():
            raise ValueError
        return path.read_text(encoding="utf-8-sig")

    allowed = tomllib.loads(read(BASELINE))
    total, missing = missing_links(files, read)
    errors = list(link_errors(missing, allowed))
    old = sum(len(lines) for pairs in missing.values() for lines in pairs.values()) - len(errors)
    for name, line in errors[:30]:
        print(f"{display(name)}:{line} [missing-link]")
    print(f"Markdown: {total} relative links, {old} historical, {len(errors)} new failures")
    return int(bool(errors) or total == 0)


def added_lines(names, patch):
    # 路径从 -z 列表获取，避免解析补丁中带引号或非 ASCII 的文件名。
    sections = re.split(rb"(?m)^diff --git ", patch)[1:]
    result = {}
    for name, section in zip(names, sections, strict=True):
        spans = []
        for match in re.finditer(rb"(?m)^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", section):
            start, length = int(match[1]), int(match[2] or b"1")
            if length:
                spans.append(range(start, start + length))
        if spans:
            result[name] = spans
    return result


def lint(base):
    args = ("--find-renames", "--diff-filter=AMTR", base, "--", "*.py")
    names = ci_git.paths(ci_git.git(*ci_git.DIFF, "--name-only", "-z", *args))
    patch = ci_git.git(*ci_git.DIFF, "--text", "--unified=0", "--inter-hunk-context=0", *args)
    changed = added_lines(names, patch)
    files = list(changed)
    failed = 0
    # 分批限制 Windows 命令行长度。禁止 Ruff 读取 PR 提供的配置、回写或直接输出源码。
    for offset in range(0, len(files), 32):
        batch = files[offset:offset + 32]
        if any(Path(p).resolve() != Path(p).absolute() for p in batch):
            raise ValueError
        result = subprocess.run(
            [sys.executable, "-I", "-m", "ruff", "check", "--isolated", "--no-cache",
             "--no-fix", "--select", "F,E9,B", "--target-version", "py312",
             "--output-format", "json", "--", *batch],
            capture_output=True, timeout=60,
        )
        if result.returncode not in (0, 1) or result.stderr:
            raise RuntimeError
        diagnostics = json.loads(result.stdout)
        if not isinstance(diagnostics, list) or bool(diagnostics) != bool(result.returncode):
            raise ValueError
        for item in diagnostics:
            name = Path(item["filename"]).relative_to(Path.cwd()).as_posix()
            row, code = item["location"]["row"], item["code"]
            if (name not in batch or type(row) is not int or not re.fullmatch(r"[A-Z]+\d+", code)):
                raise ValueError
            if any(row in span for span in changed[name]):
                failed += 1
                if failed <= 30:
                    print(f"{display(name)}:{row} [{code}]")
    print(f"Ruff: {len(files)} changed Python files, {failed} new line findings")
    return int(bool(failed))


def canonical(name):
    return re.sub(r"[-_.]+", "-", name.lower())


def pins(text):
    packages = {}
    for line in text.splitlines():
        line = line.partition("#")[0].strip()
        if line:
            match = re.fullmatch(r"([a-zA-Z0-9_.-]+)==([\w.+!-]+)", line)
            if not match or canonical(match[1]) in packages:
                raise ValueError
            packages[canonical(match[1])] = match[2]
    if not packages:
        raise ValueError
    return packages


def drift(expected, installed):
    return {name: "different" if name in installed else "missing"
            for name, version in expected.items() if installed.get(name) != version}


def deps(profile):
    installed = {canonical(d.name): d.version for d in metadata.distributions() if d.name}
    locks = {k: pins(p.read_text(encoding="utf-8-sig")) for k, p in LOCKS.items()}
    if profile == "ci" and installed.get("torch", "").endswith("+cpu"):
        installed["torch"] = installed["torch"].removesuffix("+cpu")
    mismatch = drift(locks[profile], installed)
    counts = Counter(mismatch.values())
    shared = {k for k in locks["ci"].keys() & locks["cuda"].keys()
              if locks["ci"][k].split("+")[0] != locks["cuda"][k].split("+")[0]}
    print(f"Dependencies ({profile}): {len(locks[profile])} pinned, {counts['missing']} missing, "
          f"{counts['different']} different. CPU/CUDA lock differences: {len(shared)}.")
    if mismatch:
        print("::warning::Dependency drift in " + profile + " environment")
        for name in sorted(mismatch):
            print(f"{display(name)} [{mismatch[name]}]")
    if profile == "cuda":
        ci_delta = Counter(drift(locks["ci"], installed).values())
        print(f"Local vs. CPU constraints (informational): {ci_delta['different']} different, "
              f"{ci_delta['missing']} not installed.")
    elif shared:
        print("Cross-profile differences (informational): " + ", ".join(map(display, sorted(shared))))
    return 0
