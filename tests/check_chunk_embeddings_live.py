"""复用已识别的真实切片，只调用本地 BGE-M3，保存增强向量及验收结果。"""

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
from kb.import_process.bge_embeddings import load_bge_model
from kb.import_process.chunk_embeddings import vectorize_document_chunks
from kb.import_process.item_services import load_item_config
from workflow_logging import configure_logging, logger, log_step


@log_step
def run_live(backup: Path, output_dir: Path) -> dict:
    """真实编码全部切片，核对输入不变、元数据/正文保留及缓存仅一次加载。"""
    source_bytes = backup.read_bytes()
    data = json.loads(source_bytes.decode("utf-8"))
    before = deepcopy(data)
    settings = load_item_config()
    cached_before = load_bge_model.cache_info()
    update = vectorize_document_chunks(data["chunks"], data["item_name"], settings)
    cached_after = load_bge_model.cache_info()
    if data != before or backup.read_bytes() != source_bytes:
        raise AssertionError("Original backup or input was modified")
    # 成功与部分失败产物均保留，失败不会丢失原切片。
    payload = {**data, **update, "previous_chunk_json_path": str(backup.resolve())}
    target = output_dir / "enhanced_chunks.json"
    partial = target.with_suffix(".json.part")
    partial.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    partial.replace(target)
    logger.info("[run_live] 切片增强结果已保存 | 路径=%s", target)
    if update["chunk_embedding_status"] != "complete":
        raise AssertionError("Some chunk batches failed; inspect saved stats and failed IDs")
    for original, chunk in zip(data["chunks"], update["chunks"], strict=True):
        if any(chunk[k] != v for k,v in original.items() if k not in {"dense_vector", "sparse_vector"}):
            raise AssertionError("Original chunk fields changed")
        if len(chunk["dense_vector"]) != 1024 or not chunk["sparse_vector"]:
            raise AssertionError("Missing Dense/Sparse vector")
        if not math.isclose(math.sqrt(sum(v*v for v in chunk["dense_vector"])), 1, abs_tol=1e-6):
            raise AssertionError("Dense vector is not normalized")
        if not all(type(k) is int and type(v) is float for k,v in chunk["sparse_vector"].items()):
            raise AssertionError("Sparse vector types are not native Python values")
    if cached_after.misses - cached_before.misses > 1:
        raise AssertionError("Model was initialized multiple times")
    report = {"status":"PASS", "source_backup":str(backup.resolve()),
              "source_sha256":hashlib.sha256(source_bytes).hexdigest(), "enhanced_chunks_path":str(target.resolve()),
              "statistics":update["chunk_embedding_stats"], "dense_dimension":1024,
              "sparse_nonzero_min":min(len(c["sparse_vector"]) for c in update["chunks"]),
              "sparse_nonzero_max":max(len(c["sparse_vector"]) for c in update["chunks"]),
              "original_unchanged":True, "original_chunk_fields_preserved":True,
              "model_loads":cached_after.misses-cached_before.misses,
              "model_cache_hits":cached_after.hits-cached_before.hits,
              "recipe":"item_name + newline + content", "milvus_chunk_write_performed":False}
    (output_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[run_live] 验收完成 | 成功切片=%d | 模型加载次数=%d | 报告目录=%s",
                len(update["chunks"]), report["model_loads"], output_dir)
    return report


def main():
    """为每次真实向量测试创建独立目录，只输出数量、状态及文件位置。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup", type=Path, required=True)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    output = Path(tempfile.mkdtemp(prefix="chunk_vectors_", dir=ROOT / "outputs"))
    configure_logging(output)
    try:
        run_live(args.backup, output)
    except Exception as error:
        print("FAIL:", type(error).__name__, "查看本次日志与保留的切片结果")
        return 1
    print("PASS:", output / "report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
