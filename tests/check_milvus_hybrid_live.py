"""读取已入库文档的向量，执行只读混合检索；不调用模型，不写入或删除集合。"""

import argparse
import json
from pathlib import Path
import sys
import uuid

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kb.milvus_client import get_milvus_client, milvus_client
from kb.milvus_filters import build_milvus_string_eq_filter
from workflow_logging import configure_logging, logger, log_step


@log_step
def check_hybrid(backup_path):
    """验证同实例复用、加权搜索、过滤命中/无命中、输出字段与输入不变。"""
    backup = json.loads(Path(backup_path).read_text(encoding="utf-8"))
    document_id = backup["item_document_id"]
    if backup.get("item_storage_status") != "stored":
        raise ValueError("需要已入库的主体节点备份")
    try:
        first = get_milvus_client()
        if first is not get_milvus_client():
            raise AssertionError("Global SDK client was not reused")
        reqs = milvus_client.build_hybrid_search_requests(backup["item_dense_vector"], backup["item_sparse_vector"], limit=5)
        results = milvus_client.hybrid_search(reqs, ranker_weights=(0.6, 0.4),
                                             search_params={"consistency_level": "Strong"})
        if results is None or not results or not any(hit["id"] == document_id for hit in results[0]):
            raise AssertionError("Stored document was not found by hybrid search")
        target = next(hit for hit in results[0] if hit["id"] == document_id)
        if target["entity"].get("item_name") != backup["item_name"]:
            raise AssertionError("item_name output differs from stored document")
        filtered = milvus_client.build_hybrid_search_requests(
            backup["item_dense_vector"], backup["item_sparse_vector"],
            expr=build_milvus_string_eq_filter("id", document_id), limit=5)
        exact = milvus_client.hybrid_search(filtered, norm_score=False, limit=1)
        if exact is None or len(exact[0]) != 1 or exact[0][0]["id"] != document_id:
            raise AssertionError("Filtered hybrid search failed")
        no_match = milvus_client.build_hybrid_search_requests(
            backup["item_dense_vector"], backup["item_sparse_vector"],
            expr=build_milvus_string_eq_filter("id", "hybrid_probe_" + uuid.uuid4().hex))
        empty = milvus_client.hybrid_search(no_match, search_params={"topk": 2})
        if empty != [[]]:
            raise AssertionError("No-match result must be [[]], distinct from failure None")
        logger.info("[check_hybrid] 只读验收完成 | 普通命中=%d | 精确命中=1 | 空查询命中=0", len(results[0]))
        return {"status": "PASS", "singleton_reused": True, "read_only": True,
                "dense_metric": reqs[0].param["metric_type"], "sparse_metric": reqs[1].param["metric_type"],
                "hybrid_hit_count": len(results[0]), "expected_document_found": True,
                "output_item_name_verified": True, "filtered_hit_count": 1, "empty_result": empty,
                "norm_score_true_and_false": True, "input_backup_unchanged":
                json.loads(Path(backup_path).read_text(encoding="utf-8")) == backup}
    finally:
        milvus_client.close()


def main():
    """读取项目配置、接收主体 JSON 备份，保存脱敏验收报告。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    configure_logging(ROOT / "outputs/deployment")
    try:
        report = check_hybrid(args.backup)
    except Exception as error:
        print("FAIL:", type(error).__name__, "详见日志中的异常类型与位置")
        return 1
    path = ROOT / "outputs/deployment" / ("milvus_hybrid_" + uuid.uuid4().hex + ".json")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
