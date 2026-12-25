"""使用用户提供的 3+3 条模拟数据验证 RRF，并生成可查看的安全日志。"""

from copy import deepcopy
from fractions import Fraction
import json
import math
from pathlib import Path
import sys
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.query_process.agent.nodes.node_rrf import node_rrf
from workflow_logging import configure_logging, logger, log_step


@log_step
def run_example(log_file: Path) -> dict:
    """固定 k=60、两路权重=1，校验用户样例的完整排名、字段及输入隔离。"""
    mock_embedding_chunks = [
        {"id": "doc_1", "pk": "pk_1", "file_title": "操作手册_v1.pdf",
         "item_name": "HAK 180 烫金机", "content": "内容1：打开电源开关...", "score": 0.9},
        {"id": "doc_2", "pk": "pk_2", "file_title": "维修指南.pdf",
         "item_name": "HAK 180 烫金机", "content": "内容2：遇到故障请联系...", "score": 0.8},
        {"id": "doc_3", "pk": "pk_3", "file_title": "参数表.xlsx",
         "item_name": "HAK 180 烫金机", "content": "内容3：电压220V...", "score": 0.7},
    ]
    mock_hyde_chunks = [
        {"id": "doc_3", "pk": "pk_3", "file_title": "参数表.xlsx",
         "item_name": "HAK 180 烫金机", "content": "内容3：电压220V...", "score": 0.85},
        {"id": "doc_1", "pk": "pk_1", "file_title": "操作手册_v1.pdf",
         "item_name": "HAK 180 烫金机", "content": "内容1：打开电源开关...", "score": 0.82},
        {"id": "doc_4", "pk": "pk_4", "file_title": "安全须知.docx",
         "item_name": "HAK 180 烫金机", "content": "内容4：操作时请佩戴手套...", "score": 0.75},
    ]
    mock_state = {
        "session_id": "test_rrf_session", "is_stream": False,
        "embedding_chunks": mock_embedding_chunks,
        "hyde_embedding_chunks": mock_hyde_chunks,
        # 固定本次参数，避免个人 .env 的权重或 TopK 改变这个样例的预期。
        "retrieval_plan": {"rrf_k": 60, "rrf_top_k": 10,
                           "rrf_weights": {"question_vector": 1.0, "hyde_vector": 1.0}},
    }
    before = deepcopy(mock_state)
    check = TestCase()
    logger.info("[rrf_user_example] 启动本地模拟测试 | Embedding=3 | HyDE=3 | 网络调用=0")
    result = node_rrf(mock_state)
    chunks = result["rrf_chunks"]

    # 独立用分数计算，不调用被测算法构造预期值。
    expected = [
        ("doc_1", "pk_1", Fraction(1, 61) + Fraction(1, 62), {"question_vector": 1, "hyde_vector": 2}),
        ("doc_3", "pk_3", Fraction(1, 63) + Fraction(1, 61), {"question_vector": 3, "hyde_vector": 1}),
        ("doc_2", "pk_2", Fraction(1, 62), {"question_vector": 2}),
        ("doc_4", "pk_4", Fraction(1, 63), {"hyde_vector": 3}),
    ]
    check.assertEqual(len(chunks), 4)
    check.assertEqual([chunk["id"] for chunk in chunks], [row[0] for row in expected])
    originals = {chunk["pk"]: chunk for chunk in mock_hyde_chunks}
    originals.update({chunk["pk"]: chunk for chunk in mock_embedding_chunks})
    original_scores = {
        "question_vector": {chunk["pk"]: chunk["score"] for chunk in mock_embedding_chunks},
        "hyde_vector": {chunk["pk"]: chunk["score"] for chunk in mock_hyde_chunks},
    }
    ranking = []
    for rank, (chunk, (doc_id, pk, score, ranks)) in enumerate(zip(chunks, expected), 1):
        check.assertEqual(chunk["pk"], pk)
        check.assertEqual(chunk["chunk_id"], pk)
        check.assertTrue(math.isclose(chunk["rrf_score"], float(score), rel_tol=0, abs_tol=1e-14))
        check.assertEqual(chunk["source_ranks"], ranks)
        check.assertEqual(chunk["source_scores"], {source: original_scores[source][pk] for source in ranks})
        for field in ("id", "pk", "file_title", "item_name", "content", "score"):
            check.assertEqual(chunk[field], originals[pk][field])
        row = {"rank": rank, "id": doc_id, "pk": pk, "chunk_id": chunk["chunk_id"],
               "rrf_score": chunk["rrf_score"], "source_ranks": ranks}
        ranking.append(row)
        # 只记录这个样例的人工 ID 和分数，不把正文写进日志。
        logger.info("[rrf_user_example] Rank=%d | ID=%s | chunk_id=%s | RRF=%.12f",
                    rank, doc_id, chunk["chunk_id"], chunk["rrf_score"])

    check.assertEqual(mock_state, before)
    check.assertEqual(chunks, result["retrieved_chunks"])
    for left, right in zip(chunks, result["retrieved_chunks"]):
        check.assertIsNot(left, right)
        check.assertIsNot(left["source_ranks"], right["source_ranks"])
    logger.info("[rrf_user_example] PASS | 交叉文档保留 | 并集=4 | 排名与分数正确 | 原字段保留 | 输入未修改 | 输出副本独立")
    report = {
        "status": "passed", "embedding_count": 3, "hyde_count": 3,
        "overlap_count": 2, "fused_count": len(chunks), "k": 60, "weights": [1.0, 1.0],
        "ranking_verified": True, "scores_verified": True, "input_unchanged": True,
        "original_fields_preserved": True, "output_copies_independent": True,
        "ranking": ranking, "log_file": str(log_file.relative_to(ROOT)),
    }
    report_path = log_file.parent.parent / f"{log_file.stem}_result.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[rrf_user_example] 结果摘要已保存 | 输出=%s", report_path)
    return report


if __name__ == "__main__":
    log_file = configure_logging(ROOT / "outputs" / "rrf_user_example")
    try:
        run_example(log_file)
    except Exception:
        # run_example 的 log_step 已记录异常类型和位置，不输出异常正文。
        print("FAIL: 本地测试失败，请查看日志。")
        raise SystemExit(1) from None
    print("PASS: 用户提供的 RRF 模拟数据验证通过，详情见日志。")
