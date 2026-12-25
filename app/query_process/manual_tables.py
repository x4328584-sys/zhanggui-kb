"""给超长 HTML 表增加有界打分窗口，原始证据及其排名身份保持不变。"""
from functools import lru_cache
from pathlib import Path
import re
import time
import traceback

from workflow_logging import logger

TABLE = re.compile(r"</?(?:table|thead|tbody|tfoot|tr|t[hd])\b", re.I)
MAX_EXTRA = 12
MAX_PER_DOC = 4


@lru_cache(maxsize=2)
def _tokenizer(path):
    from tokenizers import Tokenizer
    tk = Tokenizer.from_file(str(path))
    tk.no_padding()
    tk.no_truncation()
    return tk


def table_views(text, title, fits):
    """只改打分副本。保留列边界，单行过长时整片退回原始打分。"""
    if not TABLE.search(text) or fits(title+text):
        return []
    data = re.sub(r"</tr\s*>", "\n", text, flags=re.I)
    data = re.sub(r"</t[dh]\s*>", " | ", data, flags=re.I)
    data = re.sub(r"</?(?:table|thead|tbody|tfoot|tr|t[dh])\b[^>]*>", "", data, flags=re.I)
    # 限制异常大表和异常长用户问题的额外分词开销。
    rows = [r.strip() for r in data.splitlines() if r.strip()]
    if not rows or len(rows) > 256:
        return []
    windows = []
    current = ""
    for row in rows:
        candidate = (current+"\n"+row).strip()
        if fits(title+candidate):
            current = candidate
        elif current and len(windows) < MAX_PER_DOC-1 and fits(title+row):
            windows.append(title+current)
            current = row
        else:
            return []
    windows.append(title+current)
    return windows


def extra_pairs(query, docs, config):
    """附加视图按原文序号映射，任何分词异常均不影响原打分。"""
    started = time.monotonic()
    candidates = [(i, d) for i, d in enumerate(docs) if d.get("source_type") == "milvus"
                  and d.get("source") == "local" and TABLE.search(d["text"])]
    if not candidates:
        return []
    pairs = []
    try:
        root = Path(__file__).resolve().parents[2]
        tk = _tokenizer((root / config.model_path / "tokenizer.json").resolve())
        if len(tk.encode(query).ids) >= config.max_length-8:
            return []
        def fits(text):
            return len(tk.encode(query, text).ids) <= config.max_length
        for i, doc in candidates:
            title = doc.get("title", "").strip()
            views = table_views(doc["text"], title+"\n" if title else "", fits)
            if len(pairs)+len(views) <= MAX_EXTRA:
                pairs.extend((i, text) for text in views)
    except Exception as error:
        line = traceback.extract_tb(error.__traceback__)[-1]
        logger.warning("[manual_tables] 跳过附加打分 | 类型=%s | 位置=%s:%d",
                       type(error).__name__, Path(line.filename).name, line.lineno)
        return []
    logger.info("[manual_tables] 表格候选=%d | 附加窗口=%d | 耗时=%.3fs",
                len(candidates), len(pairs), time.monotonic()-started)
    return pairs
