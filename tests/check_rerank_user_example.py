"""用用户提供的五条模拟文档验证真实本地 Reranker，保存日志及专用评分报告。"""

from copy import deepcopy
import importlib
import json
import math
from pathlib import Path
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from workflow_logging import configure_logging, logger, log_step

NODE = importlib.import_module("app.query_process.agent.nodes.node_rerank")


@log_step
def main(log_file: Path):
    started = time.monotonic()
    mock_rrf_chunks = [
        {"chunk_id": "local_1", "content": "RRF是一种倒数排名融合算法", "title": "算法介绍", "score": 0.9},
        {"chunk_id": "local_2", "content": "BGE是一个强大的重排序模型", "title": "模型介绍", "score": 0.8},
        {"chunk_id": "local_3", "content": "无关的测试文档内容", "title": "测试文档", "score": 0.1},
    ]
    mock_web_docs = [
        {"title": "Rerank技术详解", "url": "http://web.com/1",
         "snippet": "Rerank即重排序，常用于RAG系统的第二阶段"},
        {"title": "无关网页", "url": "http://web.com/2", "snippet": "今天天气不错，适合出去游玩"},
    ]
    mock_state = {
        "session_id": "test_rerank_session", "rewritten_query": "什么是RRF和Rerank？",
        "rrf_chunks": mock_rrf_chunks, "web_search_docs": mock_web_docs, "is_stream": False,
    }
    before = deepcopy(mock_state)
    captured = {}
    real_score_documents = NODE.score_documents

    def capture_real_scores(*args, **kwargs):
        # 只观察真实结果，不替换模型、不改动分数，也不重复推理。
        scored = real_score_documents(*args, **kwargs)
        captured["scored"] = deepcopy(scored)
        return scored

    logger.info("[rerank_user_example] 启动本地真实模型测试 | 本地=3 | Web=2 | 外部接口调用=0")
    with patch.object(NODE, "score_documents", side_effect=capture_real_scores):
        result = NODE.node_rerank(mock_state)
    scored = captured["scored"]
    reranked = result.get("reranked_docs", [])
    assert mock_state == before, "输入状态发生变化"
    assert len(scored) == 5, "存在候选未评分"
    assert all(math.isfinite(row["score"]) and 0 <= row["score"] <= 1 for row in scored)
    assert all(a["score"] >= b["score"] for a, b in zip(scored, scored[1:]))
    assert {row["doc"]["chunk_id"] for row in scored if row["doc"]["source"] == "local"} == {
        "local_1", "local_2", "local_3",
    }
    assert {row["doc"]["title"] for row in scored if row["doc"]["source"] == "web"} == {
        "Rerank技术详解", "无关网页",
    }

    # 根据本次真实分数独立核对截断规则，不强制预设前三条或固定排序。
    eligible = [row for row in scored if row["score"] >= NODE.MIN_RELEVANCE_SCORE]
    keep = min(NODE.MAX_TOPK, len(eligible))
    reason = "上限或实际数量" if eligible else "无合格候选"
    for index in range(NODE.MIN_TOPK, keep):
        if eligible[index - 1]["score"] - eligible[index]["score"] + 1e-12 >= NODE.SCORE_DROP_THRESHOLD:
            keep, reason = index, "相邻分数断崖"
            break
    expected = eligible[:keep]
    assert len(reranked) == keep <= 10
    assert [doc["evidence_id"] for doc in reranked] == [row["doc"]["evidence_id"] for row in expected]
    for doc, row in zip(reranked, expected):
        assert doc["score"] == doc["rerank_score"] == row["score"]
        assert doc["text"] == row["doc"]["text"] and doc["source"] == row["doc"]["source"]
        if "score" in row["doc"]:
            assert doc["retrieval_score"] == row["doc"]["score"]
    selected_ids = {doc["evidence_id"] for doc in reranked}
    rankings = [{
        "rank_before_topk": index, "source": row["doc"]["source"],
        "chunk_id": row["doc"]["chunk_id"], "title": row["doc"]["title"],
        "score": row["score"], "selected": row["doc"]["evidence_id"] in selected_ids,
    } for index, row in enumerate(scored, 1)]
    report = {
        "status": "passed", "input_count": 5, "scored_count": len(scored),
        "output_count": len(reranked), "top1_positive": bool(reranked and reranked[0]["score"] > 0),
        "input_unchanged": True, "scores_and_selection_verified": True,
        "model": "bge-reranker-v2-m3", "real_model": True, "external_api_calls": 0,
        "selection_reason": reason, "low_score_excluded": len(scored) - len(eligible),
        "max_topk": NODE.MAX_TOPK, "min_score": NODE.MIN_RELEVANCE_SCORE,
        "score_drop_threshold": NODE.SCORE_DROP_THRESHOLD, "rankings": rankings,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "log_file": str(log_file.relative_to(ROOT)),
    }
    destination = log_file.parent.parent / f"{log_file.stem}_result.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[rerank_user_example] PASS | 输入=5 | 已评分=%d | 保留=%d | 原因=%s | 报告=%s",
                len(scored), len(reranked), reason, destination)

    # 以下仅为用户指定固定模拟数据的演示报告，不将正文/评分加入通用业务日志。
    print("\n" + "=" * 50)
    print(">>> node_rerank 本地真实模型测试结果")
    print(f"输入文档总数: 5；已评分: {len(scored)}；输出文档总数: {len(reranked)}")
    print("全部候选排名（含被截断项）:")
    for row in rankings:
        print(f"Rank {row['rank_before_topk']}: Source={row['source']}, "
              f"ID={row['chunk_id']}, Title={row['title']}, Score={row['score']:.6f}, "
              f"Selected={row['selected']}")
    if reranked:
        print("[PASS] 真实模型打分、降序排序及动态截断校验通过")
    else:
        print("[PASS] 全部候选低于阈值，安全返回空列表；请检查语义相关性或阈值")
    print(f"日志: {log_file}\n报告: {destination}")
    return report


if __name__ == "__main__":
    print("\n" + "=" * 50 + "\n>>> 启动 node_rerank 本地测试\n" + "=" * 50)
    log_file = configure_logging(ROOT / "outputs/rerank_user_example")
    try:
        main(log_file)
    except Exception as error:
        print(f"[FAIL] {type(error).__name__}；位置见测试日志")
        raise SystemExit(1) from None
