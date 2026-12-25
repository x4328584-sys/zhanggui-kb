"""将已生成的切片双向量真实入库，重复写入并回读核对；不重新调用模型。"""
import argparse
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kb.import_process.chunk_storage import build_chunk_record, store_document_chunks
from kb.import_process.item_services import load_item_config
from kb.milvus_client import milvus_client, _sdk_operation
from kb.milvus_filters import build_milvus_string_eq_filter
from workflow_logging import configure_logging, logger, log_step


@log_step
def run_live(backup: Path, output: Path) -> dict:
    """两次稳定主键写入，强一致回读所有字段及向量，再验证三条混合搜索。"""
    source = backup.read_bytes()
    state = json.loads(source.decode("utf-8"))
    before = deepcopy(state)
    settings = load_item_config()
    try:
        client = milvus_client.get_client(settings)
        first = store_document_chunks(state, settings, client=client)
        saved = output / "stored_chunks.json"
        saved.write_text(json.dumps({**state, **first, "previous_chunk_json_path": str(backup.resolve())},
                                   ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        logger.info("[run_live] 写入状态已备份 | 路径=%s", saved)
        if first["chunk_storage_status"] != "stored":
            raise AssertionError("Not all chunks were acknowledged; saved status available")
        expr = build_milvus_string_eq_filter("document_id", state["item_document_id"])
        name = settings.milvus_chunk_collection
        with _sdk_operation("chunk_readback_first"):
            initial = client.query(name, filter=expr, output_fields=["id"], limit=16384,
                                   consistency_level="Strong", timeout=settings.timeout)
        second = store_document_chunks(state, settings, client=client)
        if second["chunk_storage_status"] != "stored":
            raise AssertionError("Repeat upsert was not acknowledged")
        with _sdk_operation("chunk_readback_all"):
            rows = client.query(name, filter=expr, output_fields=["*"], limit=16384,
                                consistency_level="Strong", timeout=settings.timeout)
        expected = {r["id"]: r for r in (build_chunk_record(c, state) for c in state["chunks"])}
        if len(initial) != len(expected) or len(rows) != len(expected) or {r["id"] for r in rows} != set(expected):
            raise AssertionError("Document record count or primary keys differ")
        for row in rows:
            original = expected[row["id"]]
            for key, value in original.items():
                if key not in {"dense", "sparse"} and row[key] != value:
                    raise AssertionError("Stored text or metadata differs")
            if len(row["dense"]) != 1024 or not all(math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-7)
                    for a, b in zip(row["dense"], original["dense"], strict=True)):
                raise AssertionError("Dense vector readback differs")
            sparse = {int(k): float(v) for k, v in row["sparse"].items()}
            if set(sparse) != set(original["sparse"]) or not all(math.isclose(v, sparse[k], rel_tol=1e-6, abs_tol=1e-7)
                    for k, v in original["sparse"].items()):
                raise AssertionError("Sparse vector readback differs")
        probes = list(dict.fromkeys([0, len(state["chunks"])//2, len(state["chunks"])-1]))
        for index in probes:
            record = build_chunk_record(state["chunks"][index], state)
            reqs = milvus_client.build_hybrid_search_requests(record["dense"], record["sparse"], expr=expr, limit=5)
            hits = milvus_client.hybrid_search(reqs, collection_name=name, limit=5,
                                             output_fields=["content", "chunk_id", "item_name"],
                                             search_params={"consistency_level": "Strong"})
            if not hits or record["id"] not in {hit["id"] for hit in hits[0]}:
                raise AssertionError("Stored chunk not found in hybrid top 5")
        if state != before or backup.read_bytes() != source:
            raise AssertionError("Input was modified")
        report = {"status": "PASS", "collection": name, "document_id": state["item_document_id"],
                  "statistics": first["chunk_storage_stats"], "count_after_first": len(initial),
                  "count_after_repeat": len(rows), "all_text_and_metadata_verified": True,
                  "all_dense_sparse_verified": True, "hybrid_self_probes": len(probes),
                  "singleton_reused": client is milvus_client.get_client(settings),
                  "source_sha256": hashlib.sha256(source).hexdigest(), "source_unchanged": True,
                  "stored_backup": str(saved.resolve()), "model_calls": 0}
        (output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("[run_live] 验收通过 | 记录=%d | 重复写入后=%d | 搜索验证=%d", len(initial), len(rows), len(probes))
        return report
    finally:
        milvus_client.close()


def main():
    """加载配置并创建独立验收目录，失败仅输出类型，不暴露服务响应。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    (ROOT / "outputs").mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="chunk_storage_", dir=ROOT / "outputs"))
    configure_logging(output)
    try:
        run_live(args.backup, output)
    except Exception as error:
        print("FAIL:", type(error).__name__, "查看目录:", output)
        return 1
    print("PASS:", output / "report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
