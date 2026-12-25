"""手册重排对照。P28 副本保护与 P29 章节视图独立启用。"""
import math
from pathlib import Path
import re
import traceback
import unicodedata

from app.query_process.manual_tables import TABLE, _tokenizer
from workflow_logging import logger


def _local(doc):
    return doc.get("source") == "local" and doc.get("source_type") == "milvus"


def scoring_query(query, docs, names):
    """单型号范围已锁定时消除句首重复的商品名，保留原始问题与比较条件。"""
    if (not isinstance(names, (tuple, list)) or len(names) != 1 or not docs
            or not isinstance(names[0], str) or not names[0].strip()
            or any(not _local(d) or d.get("item_name") != names[0] for d in docs)):
        return query
    label = names[0].strip()
    if not re.search(r"[0-9]", label):
        return query
    match = re.match(re.escape(label) + r"(?:\s*[,，:：。]\s*|\s+)", query, re.I)
    if not match:
        return query
    rest = query[match.end():].strip()
    if (len(rest) < 4 or re.search(r"^(和|或|跟|与|及|比|对)|比较|对比|相比|区别|分别|各自", rest)
            or label.casefold() in rest.casefold()):
        return query
    logger.info("[manual_ranking] 单一已确认型号 | 省略打分副本中的独立句首型号 | 候选=%d", len(docs))
    return rest


def _compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).casefold()


def section_texts(query, docs, texts, config, view):
    """替换评分视图，不删正文、不改文档或表格窗口。优先末级，逐级尝试补齐。"""
    if view not in ("leaf", "path2"):
        raise ValueError("不支持的章节视图")
    result = texts.copy()
    tokenizer = None
    skipped = changed = 0
    for i, doc in enumerate(docs):
        meta = doc.get("metadata")
        path = meta.get("headings") if isinstance(meta, dict) else None
        if not _local(doc) or not isinstance(path, list):
            continue
        title = doc.get("title", "").strip()
        seen = _compact(title) + "\n" + _compact(doc["text"][:64])
        labels = []
        for part in reversed(path[-(2 if view == "path2" else 1):]):
            if not isinstance(part, str):
                continue
            label = part.strip().rstrip("：:")
            if (not 1 <= len(label) <= 64 or re.search(r"[\r\n�<>]|://", label)
                    or _compact(label) in seen):
                continue
            candidate = "\n".join((title, " > ".join([label, *labels]), doc["text"])).strip()
            try:
                if tokenizer is None:
                    root = Path(__file__).resolve().parents[2]
                    tokenizer = _tokenizer((root / config.model_path / "tokenizer.json").resolve())
                if len(tokenizer.encode(query, candidate).ids) > config.max_length:
                    skipped += 1
                    continue
            except Exception as exc:
                frame = traceback.extract_tb(exc.__traceback__)[-1]
                logger.warning("[manual_ranking] 回退原评分文本 | 类型=%s | 位置=%s:%d",
                               type(exc).__name__, Path(frame.filename).name, frame.lineno)
                return texts.copy()
            labels.insert(0, label)
            seen += "\n" + _compact(label)
            result[i] = candidate
        changed += bool(labels)
    logger.info("[manual_ranking] 视图=%s | 替换=%d | 超长跳过=%d", view, changed, skipped)
    return result


def heading_pairs(query, docs, config):
    """只对问题明示且正文开头缺失的末级章节增加打分副本。"""
    candidates = []
    question = _compact(query)
    for i, doc in enumerate(docs):
        meta = doc.get("metadata")
        if not _local(doc) or not isinstance(meta, dict):
            continue
        path = meta.get("headings")
        if not isinstance(path, list) or not path or not isinstance(path[-1], str):
            continue
        label = path[-1].strip().rstrip("：:")
        if not 3 <= len(label) <= 40 or re.search(r"[\r\n�<>]|://", label):
            continue
        key = _compact(label)
        if (len(key) < 3 or key not in question or key in _compact(doc["text"][:64])
                or key in _compact(doc.get("title","")) or key in ("目录","索引","插图目录","表格目录")):
            continue
        view = "\n".join((doc.get("title","").strip(), label, doc["text"])).strip()
        candidates.append((i,view))
    if not candidates:
        return []
    try:
        root = Path(__file__).resolve().parents[2]
        tk = _tokenizer((root / config.model_path / "tokenizer.json").resolve())
        # 仅接受能看到完整正文的副本，超长表格继续走表格窗口。
        pairs = [(i,t) for i,t in candidates[:3] if len(tk.encode(query,t).ids) <= config.max_length]
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        logger.warning("[manual_ranking] 跳过章节副本 | 类型=%s | 位置=%s:%d",
                       type(exc).__name__, Path(frame.filename).name, frame.lineno)
        return []
    logger.info("[manual_ranking] 明示章节匹配=%d | 完整副本=%d", len(candidates),len(pairs))
    return pairs


def protect_prose(docs, before, boosted, threshold):
    """原本落后的长表格仅凭窗口不能越过同商品同版本的最高分强正文。"""
    anchors = {}
    for doc, score in zip(docs, before, strict=True):
        if (_local(doc) and score >= threshold and len(doc["text"]) <= 1200
                and not TABLE.search(doc["text"]) and doc.get("item_name") and doc.get("import_version")):
            key = doc["item_name"], doc["import_version"]
            anchors[key] = max(anchors.get(key, 0), score)
    adjusted = boosted.copy()
    guarded = 0
    for i, doc in enumerate(docs):
        if not _local(doc) or boosted[i] <= before[i]:
            continue
        anchor = anchors.get((doc.get("item_name"), doc.get("import_version")))
        if anchor is not None and before[i] < anchor <= boosted[i]:
            adjusted[i] = max(before[i], math.nextafter(anchor, 0.0))
            guarded += 1
    logger.info("[manual_ranking] 强正文分组=%d | 表格窗口限幅=%d", len(anchors),guarded)
    return adjusted
