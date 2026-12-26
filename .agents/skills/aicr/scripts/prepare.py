"""在项目根目录准备只读 AICR 材料。只写本地文件，不调用模型或执行补丁。"""
import argparse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import difflib
from hashlib import sha1, sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from uuid import uuid4

MAX_FILE = 384 * 1024
MAX_PACKET = 2 * 1024 * 1024
SKIP = {".git", ".venv", ".idea", ".local", ".vscode", "models", "output", "outputs",
        "tmp", "data", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache",
        ".ruff_cache", "customer_data", "credentials", "secrets"}
TEXT = {".py", ".md", ".txt", ".html", ".js", ".cjs", ".ts", ".css", ".toml",
        ".yaml", ".yml", ".ps1", ".sh", ".ini", ".cfg"}
SENSITIVE = re.compile(
    r"(?i)(?:\b(?:sk-|ghp_|github_pat_|AKIA|LTAI)[a-z0-9_-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|bearer\s+[a-z0-9_./+=-]{6,}"
    r"|(?:[?&](?:x-amz-signature|signature|token|access_token|sig|api_key)=)"
    r"|://[^/\s:@]+:[^/\s@]+@|(?<!\d)1[3-9]\d{9}(?!\d)"
    r"|(?:password|passwd|secret|api[_-]?key|access[_-]?key|token|authorization)"
    r"""['"]?\s*[:=]\s*['"]?[a-z0-9_./+=-]{6,})""")
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def allowed(name):
    path = PurePosixPath(name)
    return (bool(name) and not path.is_absolute() and path.as_posix() == name
            and not re.search(r"[\x00-\x1f:\\]", name)
            and ".." not in path.parts and not SENSITIVE.search(name)
            and not any(part.lower() in SKIP or part.lower().startswith(".env") for part in path.parts)
            and (path.suffix.lower() in TEXT or path.name in {".gitignore", "Dockerfile", "offline_checks.json"}))


def sanitize(text):
    cleaned = []
    count = 0
    private = False
    for line in text.splitlines(keepends=True):
        if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", line):
            private = True
        if private or SENSITIVE.search(line):
            count += 1
            prefix = line[:1] if line[:1] in ("+", "-", " ") else ""
            cleaned.append(prefix + "[已遮盖]\n")
        else:
            cleaned.append(line)
        if re.search(r"-----END [A-Z ]*PRIVATE KEY-----", line):
            private = False
    return "".join(cleaned), count


def read_source(root, name):
    p = root / name
    if p.resolve() != p or p.is_symlink() or not p.is_file() or p.stat().st_size > MAX_FILE:
        raise ValueError()
    text = p.read_text(encoding="utf-8-sig")
    if "\0" in text:
        raise ValueError()
    return text


def listing(root):
    if not root.is_dir():
        raise ValueError()
    names = set()

    def on_error(error):
        raise error

    for base, dirs, files in os.walk(root, onerror=on_error):
        here = Path(base)
        dirs[:] = [d for d in dirs if d.lower() not in SKIP and not d.lower().startswith(".env")]
        if any((here / d).resolve() != here / d for d in dirs):
            raise ValueError()
        for filename in files:
            name = (here / filename).relative_to(root).as_posix()
            if allowed(name):
                names.add(name)
    return names


SNAPSHOT = ".aicr-snapshot"


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def save_snapshot(root, dest):
    if dest.is_relative_to(root) or root.is_relative_to(dest):
        raise ValueError()
    names = listing(root)
    manifest = {"id": uuid4().hex, "files": {}, "scope": "reviewable-text"}
    dest.mkdir(parents=True, exist_ok=False)
    index = dest / SNAPSHOT
    index.write_text("incomplete", encoding="utf-8")
    for name in sorted(names):
        text = read_source(root, name)
        clean, count = sanitize(text)
        p = dest / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(clean, encoding="utf-8", newline="")
        manifest["files"][name] = {"before": digest(text), "stored": digest(clean), "masked": count}
    index.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return len(names)


# 以仓库根为锚点，通配符只匹配一层。目录内的规则仍沿父路径自动加载。
CROSS_RULES = {
    "kb/query_process/AGENTS.md": ("state.py",),
    "kb/import_process/AGENTS.md": (
        "kb/milvus_*.py", "reimport_chunks.py", "main.py", "main_graph.py", "workflow.py",
        "image_processing.py", "app/tool/*manual*.py", "kb/web/file_import_service.py",
        "app/recommendation/cards.py", "app/query_process/agent/nodes/node_search_embedding.py",
        "app/query_process/branch_fusion.py", "app/query_process/dialogue/alignment.py",
        "app/query_process/dialogue/subjects.py", "deploy/recovery/catalog.py",
        "deploy/recovery/restore.py", "deploy/recovery/verify.py",
    ),
    "app/AGENTS.md": (
        "kb/history.py", "kb/web/query_*.py", "kb/web/query.html", "kb/web/file_import_service.py",
        "kb/query_process/node_item_name_confirm.py", "utils/mongo_history_utils.py",
    ),
    "deploy/AGENTS.md": (
        "utils/image_url_utils.py", "image_processing.py", "kb/web/query.html",
        "app/query_process/agent/nodes/node_answer_output.py", "app/query_process/api/query_service.py",
    ),
}


def required_rules(names, patch):
    """合并路径祖先和跨目录必读规则，按层级和文件名稳定排序。"""
    rules = {"AGENTS.md"}
    for name in names:
        for parent in PurePosixPath(name).parents:
            rules.add((parent / "AGENTS.md").as_posix())
        path = PurePosixPath("/", name)
        for rule, patterns in CROSS_RULES.items():
            if any(path.match("/" + pattern) for pattern in patterns):
                rules.add(rule)
    if "retrieval_results" in patch:
        rules.add("kb/query_process/AGENTS.md")
    return sorted(rules, key=lambda p: (p.count("/"), p))


@dataclass
class Packet:
    scope: str
    baseline: str = ""
    patches: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)
    omitted: Counter = field(default_factory=Counter)
    masked: int = 0
    local_only: bool = False
    size: int = 0

    def skip(self, reason):
        self.omitted[reason] += 1
        self.local_only = True

    def add(self, name, text, *, rule=False):
        if not allowed(name):
            self.skip("filtered")
            return
        if "\0" in text or len(text) > MAX_FILE:
            self.skip("binary_or_large")
            return
        if self.size + len(text) > MAX_PACKET:
            self.skip("packet_limit")
            return
        text, count = sanitize(text)
        self.masked += count
        if count:
            self.local_only = True
        target = self.rules if rule else self.patches
        if name in target:
            self.skip("duplicate")
            return
        target[name] = text
        self.size += len(text)

    def status(self, reviewed=False):
        if not self.baseline or not self.patches and self.omitted:
            return "未审查"
        if not self.patches:
            return "无可审查变更"
        if not reviewed:
            return "未审查"
        return "部分审查" if self.omitted or self.masked else "已审查"

    def dispatch(self, *, local=None, authorized=None):
        """仅供已确认数据边界的调用方注入审查者。默认无提供方。"""
        reviewer = local if self.local_only else authorized or local
        if not self.baseline or not self.patches or not reviewer:
            return self.status(), None
        result = reviewer(self.rules, self.patches)
        return self.status(reviewed=result is not None), result


def compare(packet, root, before=None, names=None):
    old = listing(before) if before else set()
    new = listing(root) if names is None else set(names)
    manifest = {}
    if before and (before / SNAPSHOT).exists():
        data = json.loads(read_source(before, SNAPSHOT))
        if not re.fullmatch("[a-f0-9]{32}", data["id"]) or set(data["files"]) != old:
            raise ValueError()
        packet.baseline = data["id"]
        manifest = data["files"]
    for name in sorted(old | new):
        if not allowed(name):
            packet.skip("filtered")
            continue
        try:
            a = read_source(before, name) if name in old else None
            b = read_source(root, name) if name in new else None
        except (OSError, ValueError):
            packet.skip("unreadable")
            continue
        if name in manifest:
            record = manifest[name]
            if digest(a) != record["stored"]:
                packet.skip("snapshot_modified")
                continue
            if b is not None and digest(b) == record["before"]:
                continue
            if record["masked"]:
                packet.masked += record["masked"]
                packet.local_only = True
                if a == b:
                    packet.skip("masked_change")
                    continue
        if a == b:
            continue
        diff = difflib.unified_diff((a or "").splitlines(True), (b or "").splitlines(True),
                                    "a/" + name if a is not None else "/dev/null",
                                    "b/" + name if b is not None else "/dev/null")
        lines = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                        for line in diff)
        packet.add(name, lines or ("new empty file\n" if a is None else "deleted empty file\n"))


def complete_hunks(section):
    remaining = None
    for line in section.splitlines():
        if line.startswith("@@"):
            if remaining and any(remaining):
                return False
            match = HUNK.match(line)
            if not match:
                return False
            remaining = [int(x) if x is not None else 1 for x in match.groups()]
        elif remaining is not None:
            if line.startswith("\\ No newline"):
                continue
            if line[:1] not in (" ", "-", "+"):
                return False
            remaining[0] -= line[0] != "+"
            remaining[1] -= line[0] != "-"
            if min(remaining) < 0:
                return False
    if remaining is not None:
        return remaining == [0, 0]

    # 无正文的 Git 差异仅接受完整的权限变化，或索引明确指向空文件的新增/删除。
    metadata = section.splitlines()[1:]
    if len(metadata) != 2:
        return False
    mode, index = metadata
    if (mode, index) in {("old mode 100644", "new mode 100755"),
                         ("old mode 100755", "new mode 100644")}:
        return True
    change = re.fullmatch(r"(new|deleted) file mode 100(?:644|755)", mode)
    ids = re.fullmatch(r"index ([0-9a-f]{4,64})\.\.([0-9a-f]{4,64})", index)
    if not change or not ids:
        return False
    absent, blob = ids.groups() if change[1] == "new" else ids.groups()[::-1]
    if absent.strip("0") or len(blob) < len(absent):
        return False
    empty = b"blob 0\0"
    return (sha1(empty, usedforsecurity=False).hexdigest().startswith(blob)
            or sha256(empty).hexdigest().startswith(blob))


# Git 的二进制声明独占一行。文本块中的增删和上下文行带有 +、- 或空格前缀。
BINARY_HEADER = re.compile(r"^(?:GIT binary patch|Binary files .+ differ)\r?$", re.MULTILINE)


def parse_git(packet, patch):
    if not patch:
        return
    sections = re.split(r"(?m)^diff --git ", patch)
    if sections.pop(0).strip():
        packet.skip("unknown_format")
    for section in sections:
        header = section.partition("\n")[0]
        match = re.fullmatch(r"a/(.+) b/\1", header)
        if not match or not allowed(match[1]):
            packet.skip("filtered")
        elif BINARY_HEADER.search(section) or "\ufffd" in section:
            packet.skip("binary")
        elif not complete_hunks(section):
            packet.skip("incomplete_patch")
        else:
            packet.add(match[1], "diff --git " + section)


def git(root, *args):
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=root,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
                          timeout=60).stdout.decode("utf-8", "replace")


def prepare(root, *, staged=False, before=None, patch=None, offline=False):
    scope = "snapshot" if before else "patch" if patch else "staged" if staged else "worktree"
    pkt = Packet(scope, local_only=offline)
    try:
        if before:
            if before.is_relative_to(root) or root.is_relative_to(before):
                raise ValueError()
            pkt.baseline = "snapshot"
            compare(pkt, root, before)
        elif patch:
            pkt.baseline = "provided-patch"
            parse_git(pkt, patch.read_text(encoding="utf-8-sig"))
        else:
            if git(root, "rev-parse", "--show-prefix").strip():
                raise ValueError()
            pkt.baseline = git(root, "rev-parse", "--verify", "HEAD").strip()
            flags = ("--cached",) if staged else ()
            parse_git(pkt, git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color",
                               "--no-renames", *flags, pkt.baseline, "--"))
            if not staged:
                names = git(root, "ls-files", "-z", "--others", "--exclude-standard").split("\0")
                compare(pkt, root, names=filter(None, names))
        for name in required_rules(pkt.patches, "\n".join(pkt.patches.values())):
            if name == "AGENTS.md" or (root / name).exists():
                pkt.add(name, read_source(root, name), rule=True)
            elif name in CROSS_RULES:
                pkt.skip("missing_rule")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pkt.baseline = ""
        pkt.patches.clear()
        pkt.skip("baseline_or_rules_unavailable")
    return pkt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group()
    src.add_argument("--staged", action="store_true")
    src.add_argument("--before", type=Path)
    src.add_argument("--patch", type=Path)
    src.add_argument("--save-snapshot", type=Path)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    root = Path.cwd().resolve()
    if args.save_snapshot:
        try:
            print("已保存快照，文件数", save_snapshot(root, args.save_snapshot.resolve()))
            return 0
        except (OSError, ValueError) as exc:
            print("快照未完成，检查范围、敏感项与目标目录", type(exc).__name__)
            return 2
    pkt = prepare(root, staged=args.staged, before=args.before.resolve() if args.before else None,
                  patch=args.patch, offline=args.offline)
    meta = dict(scope=pkt.scope, baseline=pkt.baseline, files=len(pkt.patches),
                masked=pkt.masked, omitted=pkt.omitted, local_only=pkt.local_only,
                status=pkt.status())
    if pkt.patches:
        dest = root / ".local" / "aicr" / (datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8])
        if dest.resolve() != dest:
            raise ValueError()
        dest.mkdir(parents=True)
        for label, files in (("rules.md", pkt.rules), ("changes.diff", pkt.patches)):
            body = "\n".join(f"### {name}\n{text}" for name, text in files.items())
            (dest / label).write_text(body, encoding="utf-8", newline="")
        meta["folder"] = dest.relative_to(root).as_posix()
        (dest / "scope.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False))
    return 2 if not pkt.baseline or pkt.omitted and not pkt.patches else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as error:
        print("未审查", type(error).__name__)
        sys.exit(2)
