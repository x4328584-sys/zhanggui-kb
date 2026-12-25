"""合并本地/Web证据，分别筛选相关证据，保留知识库依据及网页补充。"""

from copy import deepcopy
from hashlib import sha256
import math
from numbers import Real
import time
from urllib.parse import urlsplit

from app.lm.reranker_utils import load_reranker_config, score_pairs
from app.query_process.agent.nodes.node_rrf import parse_milvus_results
from app.query_process.evidence_constraints import constrain_local
from app.query_process.tuning import current_query_tuning
from state import WorkflowState
from workflow_logging import logger, log_step

# 本节点统一使用全局选择策略，不读取请求中的 rerank_max_top_k 等旧占位参数。
MAX_TOPK = 10
MIN_TOPK = 1
SCORE_DROP_THRESHOLD = 0.10
MIN_RELEVANCE_SCORE = 0.10
# 有合格的知识库证据时，网页只补充少量内容；仍共享最多十条的上下文预算。
WEB_SUPPLEMENT_TOPK = 2


def _title(document: dict) -> str:
    return next((document[key].strip() for key in ("file_title", "title", "item_name")
                 if isinstance(document.get(key), str) and document[key].strip()), "")


@log_step
def merge_documents(state: WorkflowState) -> list[dict]:
    """按当前有效分支合并异构结果，保留证据元数据，返回独立的标准化列表。"""
    local_rows = state["rrf_chunks"] if "rrf_chunks" in state else state.get("retrieved_chunks", [])
    if not isinstance(local_rows, (list, tuple)):
        raise ValueError("RRF 候选必须为列表")
    branches, plan = state.get("retrieval_results", {}), state.get("retrieval_plan", {})
    if not isinstance(branches, dict) or not isinstance(plan, dict):
        raise ValueError("检索分支与计划必须为字典")
    directions = plan.get("enabled_directions")
    if directions is not None and (not isinstance(directions, list)
                                   or any(not isinstance(value, str) for value in directions)):
        raise ValueError("检索方向必须为字符串列表")
    if directions is not None and "web_search" not in directions:
        web_rows, web_status = [], "disabled"
    elif "web_search" in branches:
        branch = branches["web_search"]
        if not isinstance(branch, dict) or branch.get("status") not in ("complete", "failed", "skipped"):
            raise ValueError("Web 分支状态无效")
        web_status = branch["status"]
        web_rows = branch.get("chunks") if web_status == "complete" else []
    else:
        web_rows = state["web_search_docs"] if "web_search_docs" in state else state.get("web_chunks", [])
        web_status = "alias"
    if not isinstance(web_rows, (list, tuple)):
        raise ValueError("Web 候选必须为列表")
    logger.info("[merge_documents] RRF输入=%d | Web输入=%d | Web分支=%s",
                len(local_rows), len(web_rows), web_status)
    documents, local_seen, web_seen = [], {}, set()
    skipped, duplicates, local_count, web_count = 0, 0, 0, 0
    for entity in parse_milvus_results(local_rows):
        content = entity.get("content", entity.get("text"))
        if not isinstance(content, str) or not content.strip():
            skipped += 1
            continue
        identifier = entity.get("pk") if entity.get("pk") is not None else entity["chunk_id"]
        collection = entity.get("collection_name", "")
        key = (collection, identifier)
        if key in local_seen:
            previous = local_seen[key]
            if any(name in previous and name in entity and previous[name] != entity[name]
                   for name in ("content", "file_title", "item_name", "import_version")):
                raise ValueError("同一本地切片的内容或版本不一致")
            if previous["text"] != content.strip():
                raise ValueError("同一本地切片的正文不一致")
            duplicates += 1
            continue
        doc = deepcopy(entity)
        if doc.get("chunk_id") != identifier:
            doc.setdefault("source_chunk_id", str(doc["chunk_id"]))
        title = _title(doc)
        doc.update(text=content.strip(), title=title, doc_id=identifier, chunk_id=identifier,
                   url="", source="local", source_type="milvus", content=content)
        doc.setdefault("file_title", title)
        if not isinstance(doc.get("evidence_id"), str) or not doc["evidence_id"].strip():
            doc["evidence_id"] = f"milvus:{collection}:{identifier}"
        local_seen[key] = doc
        documents.append(doc)
        local_count += 1
    for row in web_rows:
        if not isinstance(row, dict):
            skipped += 1
            continue
        text = row.get("snippet", row.get("content"))
        url = row.get("url", row.get("source_url"))
        valid_url = False
        if isinstance(url, str) and url.strip():
            try:
                parsed = urlsplit(url.strip())
                valid_url = (parsed.scheme in ("http", "https") and bool(parsed.hostname)
                             and not any(char.isspace() for char in url.strip()))
            except ValueError:
                pass
        if not isinstance(text, str) or not text.strip() or not valid_url:
            skipped += 1
            continue
        text, url = text.strip(), url.strip()
        key = (url, text)
        if key in web_seen:
            duplicates += 1
            continue
        web_seen.add(key)
        doc = deepcopy(row)
        title = _title(doc)
        doc.update(text=text, title=title, doc_id=None, chunk_id=None, url=url, source="web",
                   content=text, file_title=title, source_type="web", source_url=url)
        doc.pop("pk", None)
        if not isinstance(doc.get("evidence_id"), str) or not doc["evidence_id"].strip():
            doc["evidence_id"] = "web:" + sha256((url + "\0" + text).encode()).hexdigest()
        documents.append(doc)
        web_count += 1
    if skipped:
        logger.warning("[merge_documents] 跳过无有效正文或网页链接的候选 | 数量=%d", skipped)
    logger.info("[merge_documents] 合并完成 | 本地=%d | Web=%d | 重复=%d | 输出=%d",
                local_count, web_count, duplicates, len(documents))
    return documents


@log_step
def extract_rerank_query(state: WorkflowState) -> str:
    """优先使用改写问题，显式空的新字段不得回退到旧问题。"""
    query = next((state[key] for key in ("rewritten_query", "rewritten_question", "original_query", "original_question")
                  if key in state), None)
    if not isinstance(query, str) or not query.strip() or len(query) > 16000:
        raise ValueError("重排问题必须为非空文本且不超过16000字符")
    logger.info("[extract_rerank_query] 查询字符数=%d", len(query.strip()))
    return query.strip()


def _valid_score(value) -> bool:
    return (isinstance(value, Real) and not isinstance(value, bool)
            and 0 <= value <= 1 and math.isfinite(value))


@log_step
def score_documents(query: str, doc_items: list[dict], config=None) -> list[dict]:
    """标题和正文构成评分文本，原文保留；返回按相关性稳定降序的 doc/score 对。"""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("重排问题不能为空")
    if not isinstance(doc_items, list) or any(not isinstance(doc, dict)
            or not isinstance(doc.get("text"), str) or not doc["text"].strip()
            or not isinstance(doc.get("title", ""), str) for doc in doc_items):
        raise ValueError("重排输入必须为包含有效text/title的标准文档列表")
    if not doc_items:
        return []
    config = config if config is not None else load_reranker_config()
    texts = [(doc.get("title", "").strip() + "\n" + doc["text"]).strip() for doc in doc_items]
    tuning = current_query_tuning()
    extras = []
    if tuning and tuning.table_views:
        from app.query_process.manual_tables import extra_pairs
        extras = extra_pairs(query.strip(), doc_items, config)
    enhanced = getattr(tuning, "manual_rerank", False)
    view = getattr(tuning, "heading_view", "raw")
    if view != "raw":
        from app.query_process.manual_ranking import section_texts
        texts = section_texts(query.strip(), doc_items, texts, config, view)
    headings = []
    if enhanced:
        from app.query_process.manual_ranking import heading_pairs
        headings = heading_pairs(query.strip(), doc_items, config)
    inputs = texts + [view for _, view in extras + headings]
    scores = score_pairs(query.strip(), inputs, config)
    if (not isinstance(scores, list) or len(scores) != len(inputs)
            or any(not _valid_score(score) for score in scores)):
        raise ValueError("重排序模型分数数量或范围无效")
    if headings:
        head_scores, scores = scores[-len(headings):], scores[:-len(headings)]
        raised = 0
        for (i, _), value in zip(headings, head_scores, strict=True):
            if value > scores[i]:
                scores[i] = value
                raised += 1
        logger.info("[score_documents] 章节副本=%d | 章节提分=%d", len(headings), raised)
    if extras:
        from app.query_process.manual_metrics import current
        raw, scores = scores[len(texts):], scores[:len(texts)]
        original = scores[:]
        for (index, _), score in zip(extras, raw, strict=True):
            scores[index] = max(scores[index], score)
        if enhanced:
            from app.query_process.manual_ranking import protect_prose
            scores = protect_prose(doc_items, original, scores, tuning.local_primary_score)
        if meter := current.get():
            meter.scores(doc_items, original, scores, extras)
    ranked = [{"doc": deepcopy(doc), "score": float(score)} for doc, score in zip(doc_items, scores)]
    ranked.sort(key=lambda row: -row["score"])
    logger.info("[score_documents] 稳定排序完成 | 输入=%d | 已打分=%d", len(doc_items), len(ranked))
    return ranked


@log_step
def dynamic_top_k(scored_docs: list[dict], *, policy=None, web=False) -> list[dict]:
    """先排除最低分以下结果，再在固定上下限内寻找首个显著相邻落差。"""
    tuning = policy if policy is not None else current_query_tuning()
    minimum = tuning.rerank_min if tuning else MIN_TOPK
    gap = tuning.score_drop if tuning else SCORE_DROP_THRESHOLD
    floor = tuning.min_relevance if tuning and not web else MIN_RELEVANCE_SCORE
    cap = tuning.local_cap if tuning and not web else MAX_TOPK
    if (type(MAX_TOPK) is not int or type(minimum) is not int or not 1 <= minimum <= cap <= MAX_TOPK <= 10
            or not _valid_score(floor) or not _valid_score(gap) or gap == 0):
        raise ValueError("全局动态TopK参数无效")
    if not isinstance(scored_docs, list) or any(not isinstance(row, dict)
            or not isinstance(row.get("doc"), dict) or not _valid_score(row.get("score")) for row in scored_docs):
        raise ValueError("动态TopK输入必须为有效doc/score列表")
    if any(left["score"] < right["score"] for left, right in zip(scored_docs, scored_docs[1:])):
        raise ValueError("动态TopK输入必须按分数降序排列")
    eligible = [row for row in scored_docs if row["score"] >= floor]
    limit = min(cap, len(eligible))
    selected, reason = limit, "上限或实际数量"
    protect = None if web else getattr(tuning, "protect_score", None)
    for cut in range(minimum, limit):
        if protect is not None and eligible[cut]["score"] >= protect:
            continue
        if eligible[cut - 1]["score"] - eligible[cut]["score"] + 1e-12 >= gap:
            selected, reason = cut, "相邻分数断崖"
            break
    logger.info("[dynamic_top_k] 输入=%d | 低分排除=%d | 下限=%d | 上限=%d | 最低分=%.2f | 断崖阈值=%.2f | 输出=%d | 原因=%s",
                len(scored_docs), len(scored_docs) - len(eligible), minimum, cap, floor,
                gap, selected, "无合格候选" if not eligible else reason)
    return deepcopy(eligible[:selected])


@log_step
def select_evidence(scored_docs: list[dict], *, query="", item_names=(), policy=None) -> list[dict]:
    """分来源执行动态截断，避免网页与本地的分差删除全部知识库证据。

    来源内部仍按模型分数与最低相关性门槛筛选；无合格本地证据时允许
    网页独立回答。有本地证据时先分配本地名额，网页最多补充两条。
    最终恢复分数降序，保留下游重排结果的排序契约。
    """
    if (not isinstance(scored_docs, list) or any(not isinstance(row, dict)
            or not isinstance(row.get("doc"), dict) or not _valid_score(row.get("score"))
            or row["doc"].get("source") not in ("local", "web") for row in scored_docs)):
        raise ValueError("证据筛选输入必须为包含local/web来源的doc/score列表")
    if any(left["score"] < right["score"] for left, right in zip(scored_docs, scored_docs[1:])):
        raise ValueError("证据筛选输入必须按分数降序排列")
    if type(WEB_SUPPLEMENT_TOPK) is not int or not 0 <= WEB_SUPPLEMENT_TOPK <= MAX_TOPK:
        raise ValueError("网页补充数量无效")
    local_rows = [row for row in scored_docs if row["doc"]["source"] == "local"]
    web_rows = [row for row in scored_docs if row["doc"]["source"] == "web"]
    tuning = policy if policy is not None else current_query_tuning()
    local_rows = constrain_local(local_rows, query, item_names, tuning)
    local_selected = dynamic_top_k(local_rows, policy=tuning)
    web_selected = dynamic_top_k(web_rows, policy=tuning, web=True)
    if local_selected:
        web_selected = web_selected[:min(WEB_SUPPLEMENT_TOPK, MAX_TOPK - len(local_selected))]
    selected = local_selected + web_selected
    selected.sort(key=lambda row: -row["score"])
    logger.info("[select_evidence] 本地输入=%d | Web输入=%d | 本地保留=%d | Web保留=%d | 输出=%d | 分支=%s",
                len(local_rows), len(web_rows), len(local_selected), len(web_selected), len(selected),
                "知识库依据与网页补充" if local_selected else "无合格本地证据")
    return selected


@log_step
def node_rerank(state: WorkflowState) -> dict:
    """合并标准化→批量打分→分来源动态TopK→局部更新标准文档及兼容字段。"""
    started = time.monotonic()
    empty = {"reranked_docs": [], "reranked_chunks": [], "query_node_trace": ["node_rerank"]}
    if state.get("query_execution_mode") == "stub":
        local = state.get("rrf_chunks", state.get("retrieved_chunks", []))
        branches = state.get("retrieval_results", {})
        branch = branches.get("web_search", {}) if isinstance(branches, dict) else {}
        web = branch.get("chunks", []) if isinstance(branch, dict) and branch else state.get("web_search_docs", [])
        logger.info("[node_rerank] RRF候选数=%d | Web候选数=%d | 目标上限=%d",
                    len(local) if isinstance(local, (list, tuple)) else 0,
                    len(web) if isinstance(web, (list, tuple)) else 0, MAX_TOPK)
        logger.info("[node_rerank] 分支=显式骨架测试 | 跳过模型 | 输出数=0")
        return empty
    docs = merge_documents(state)
    if not docs:
        logger.info("[node_rerank] 分支=无有效候选 | 跳过模型 | 输出数=0")
        return empty
    query = extract_rerank_query(state)
    names = state.get("item_names", ())
    scoring = query
    if getattr(current_query_tuning(), "manual_rerank", False):
        from app.query_process.manual_ranking import scoring_query
        scoring = scoring_query(query, docs, names)
    ranked = score_documents(scoring, docs)
    selected = select_evidence(ranked, query=query, item_names=names)
    tuning = current_query_tuning()
    if getattr(tuning, "retrieval32", False):
        from app.query_process.numbered_table import replace_picture
        question = state.get("original_query", state.get("original_question"))
        selected = replace_picture(
            selected, ranked, question, names, tuning,
            lambda hits: score_documents(scoring, hits),
            lambda rows: select_evidence(rows, query=query, item_names=names),
        )
    reranked_docs, reranked_chunks = [], []
    for row in selected:
        standard, evidence = deepcopy(row["doc"]), deepcopy(row["doc"])
        if "score" in standard:
            standard["retrieval_score"] = standard["score"]
        standard.update(score=row["score"], rerank_score=row["score"])
        evidence["rerank_score"] = row["score"]
        if evidence.get("chunk_id") is None:
            evidence.pop("chunk_id", None)
        reranked_docs.append(standard)
        reranked_chunks.append(evidence)
    logger.info("[node_rerank] 重排完成 | 候选=%d | 输出=%d | 字段=reranked_docs,reranked_chunks | 耗时=%.3fs",
                len(docs), len(reranked_docs), time.monotonic() - started)
    return {**empty, "reranked_docs": reranked_docs, "reranked_chunks": reranked_chunks}


__all__ = ["node_rerank", "merge_documents", "extract_rerank_query", "score_documents", "dynamic_top_k",
           "select_evidence", "MAX_TOPK", "MIN_TOPK", "SCORE_DROP_THRESHOLD", "MIN_RELEVANCE_SCORE",
           "WEB_SUPPLEMENT_TOPK"]
