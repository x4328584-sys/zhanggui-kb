"""只通过 Git 对象读取暂存区与提交，不读取未跟踪的本机配置。"""
import json
import os
from pathlib import Path
import re
import subprocess


def git(*args, data=None):
    # Git 诊断可能包含文件正文、远端或用户输入。只向上层传播错误类型。
    result = subprocess.run(["git", *args], input=data, capture_output=True, timeout=60, check=True)
    return result.stdout


def paths(raw):
    return [name.decode("utf-8") for name in raw.split(b"\0") if name]


def resolve(ref):
    oid = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip().decode("ascii")
    if not re.fullmatch("[0-9a-f]{40,64}", oid):
        raise ValueError
    return oid


def base_commit(ref=None):
    """PR 检出的是合并结果。用本次事件的 base 与该结果比较，行号和 Ruff 一致。"""
    if ref:
        return resolve(ref)
    event = os.getenv("GITHUB_EVENT_NAME")
    if event in ("pull_request", "push"):
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        if event == "pull_request":
            return resolve(payload["pull_request"]["base"]["sha"])
        before = payload["before"]
        if before != "0" * 40:
            return resolve(before)
        default = "origin/" + payload["repository"]["default_branch"]
        if os.environ["GITHUB_REF"] != "refs/heads/" + payload["repository"]["default_branch"]:
            return git("merge-base", "HEAD", resolve(default)).strip().decode("ascii")
    # 手动、定期及本地默认只比较当前提交，首次提交和首次推送则比较空树。
    if event != "push":
        parents = git("rev-list", "--parents", "-1", "HEAD").split()
        if len(parents) > 1:
            return parents[1].decode("ascii")
    return git("hash-object", "-t", "tree", "--stdin", data=b"").strip().decode("ascii")


DIFF = ("diff", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color")


def changed(base):
    return paths(git(*DIFF, "--name-only", "-z", base, "--"))


def index_entries(staged):
    selected = None
    if staged:
        selected = set(paths(git(*DIFF, "--cached", "--name-only", "--diff-filter=AMT", "-z", "--")))
    for record in git("ls-files", "--stage", "-z").split(b"\0"):
        if record:
            meta, raw = record.split(b"\t", 1)
            mode, oid, stage = meta.split()
            if stage != b"0" or mode == b"160000":
                raise ValueError
            name = raw.decode("utf-8")
            if selected is None or name in selected:
                yield name, oid


def revisions(base):
    # 也检查同一次推送中后来已被移除的文件版本。合并提交只对第一父提交做差异。
    revision = "HEAD" if git("cat-file", "-t", base).strip() == b"tree" else base + "..HEAD"
    raw = git("log", "--format=", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff",
              "--no-textconv", "-z", "--diff-filter=AMT", "--root", "--diff-merges=first-parent",
              revision, "--")
    fields = iter(raw.split(b"\0")[:-1])
    for meta in fields:
        mode, oid = meta.split()[1:4:2]
        if mode == b"160000":
            raise ValueError
        yield next(fields).decode("utf-8"), oid


def blobs(entries):
    """按对象批量取原文，避免逐个启动 Git。超出预算直接失败，绝不静默跳过。"""
    import io

    by_oid = {}
    for name, oid in entries:
        by_oid.setdefault(oid, set()).add(name)
    if not by_oid:
        return
    request = b"".join(oid + b"\n" for oid in by_oid)
    headers = git("cat-file", "--batch-check", data=request).splitlines()
    if len(headers) != len(by_oid) or sum(int(h.split()[2]) for h in headers) > 64 * 1024 * 1024:
        raise ValueError
    stream = io.BytesIO(git("cat-file", "--batch", data=request))
    for oid, names in by_oid.items():
        actual, kind, size = stream.readline().split()
        if (actual, kind) != (oid, b"blob"):
            raise ValueError
        raw = stream.read(int(size))
        if len(raw) != int(size) or stream.read(1) != b"\n":
            raise ValueError
        for name in sorted(names):
            yield name, raw
