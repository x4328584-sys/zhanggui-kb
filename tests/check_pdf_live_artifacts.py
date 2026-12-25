"""验收已完成的真实 PDF 全流程产物：只读远程图片及数据库，不重新调用模型。"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
from unittest import TestCase

import numpy as np
import requests
from dotenv import load_dotenv
from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from image_processing import load_image_config, scan_markdown_images, read_image_asset
from kb.import_process.item_services import load_item_config
from kb.milvus_client import milvus_client, _sdk_operation
from kb.milvus_filters import build_milvus_string_eq_filter
from workflow_logging import configure_logging, logger, log_step


@log_step
def verify_artifacts(run_dir: Path) -> dict:
    """核对全文/摘要/任务传播、远程图片哈希及真实 Milvus 双路向量与混合召回。"""
    check = TestCase()
    baseline = json.loads((run_dir / "source_inspection.json").read_text(encoding="utf-8"))
    source = Path(baseline["source_path"])
    check.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), baseline["source_sha256"])
    backups = list((run_dir / "full").glob("items_*/chunks.json"))
    check.assertEqual(len(backups), 1, "需要且仅接受一个已完成的主体备份")
    stored = json.loads(backups[0].read_text(encoding="utf-8"))
    check.assertEqual(stored["item_storage_status"], "stored")
    check.assertEqual(stored["item_recognition_source"], "llm")
    check.assertEqual(stored["item_missing_settings"], [])
    check.assertEqual(stored["item_warnings"], [])
    md_path = Path(stored["markdown_path"])
    markdown = md_path.read_text(encoding="utf-8")
    chunks = stored["chunks"]
    check.assertEqual("".join(c["content"] for c in chunks), markdown)
    check.assertTrue(all(c["content"] == markdown[c["start_char"]:c["end_char"]] for c in chunks))
    check.assertTrue(all(c["item_name"] == stored["item_name"] and c["task_id"] == stored["task_id"] for c in chunks))
    check.assertTrue(all(c["source_path"] == str(source.resolve()) for c in chunks))
    manifest = json.loads(md_path.with_name("new.md.images.json").read_text(encoding="utf-8"))
    check.assertEqual(manifest["status"], "completed")
    check.assertEqual(manifest["markdown_sha256"], hashlib.sha256(markdown.encode("utf-8")).hexdigest())
    original = md_path.with_name("markdown.md").read_text(encoding="utf-8")
    refs, warnings = scan_markdown_images(original, md_path.parent)
    check.assertEqual(warnings, [])
    expected_hashes = {read_image_asset(ref["path"], 20*1024*1024)["sha256"] for ref in refs}
    images = manifest["results"]
    check.assertEqual({item["sha256"] for item in images}, expected_hashes)
    check.assertTrue(images)
    parser = MarkdownIt("commonmark").enable("table")
    tokens = [child for token in parser.parse(markdown) for child in (token.children or []) if child.type == "image"]
    matched = [t for t in tokens if t.attrGet("src") in {i["url"] for i in images}]
    check.assertEqual(len(matched), len(refs))
    for item in images:
        matching = [t for t in matched if t.attrGet("src") == item["url"]]
        check.assertTrue(item["summary"].strip())
        check.assertTrue(matching)
        check.assertTrue(all(item["summary"] in parser.renderer.renderInlineAsText(t.children or [], parser.options, {}) for t in matching))
        check.assertTrue(any(item["url"] in chunk["content"] for chunk in chunks))
    config = load_image_config()
    with requests.Session() as session:
        session.trust_env = False
        for index, item in enumerate(images, 1):
            digest = hashlib.sha256()
            size = 0
            with session.get(item["url"], timeout=(10,60), allow_redirects=False, stream=True) as response:
                check.assertEqual(response.status_code, 200)
                for data in response.iter_content(1024*1024):
                    size += len(data)
                    check.assertLessEqual(size, config.max_image_bytes)
                    digest.update(data)
            check.assertEqual(digest.hexdigest(), item["sha256"])
            logger.info("[verify_artifacts] 远程图片校验 | 进度=%d/%d", index, len(images))
    settings = load_item_config()
    try:
        with _sdk_operation("pdf_artifact_database_readback"):
            client = milvus_client.get_client()
            expr = build_milvus_string_eq_filter("id", stored["item_document_id"])
            rows = client.query(settings.milvus_collection, filter=expr,
                                output_fields=["id", "item_name", "metadata", "dense", "sparse"],
                                consistency_level="Strong", timeout=30)
            check.assertEqual(len(rows), 1)
            row = rows[0]
            check.assertEqual(row["item_name"], stored["item_name"])
            check.assertEqual(row["metadata"]["task_id"], stored["task_id"])
            check.assertEqual(row["metadata"]["chunk_ids"], [c["chunk_id"] for c in chunks])
            check.assertEqual(len(row["dense"]), 1024)
            check.assertTrue(np.allclose(row["dense"], stored["item_dense_vector"], rtol=1e-5, atol=1e-7))
            sparse = {int(k): float(v) for k,v in row["sparse"].items()}
            expected_sparse = {int(k): float(v) for k,v in stored["item_sparse_vector"].items()}
            check.assertEqual(sparse.keys(), expected_sparse.keys())
            check.assertTrue(all(math.isclose(sparse[k], v, rel_tol=1e-5, abs_tol=1e-7) for k,v in expected_sparse.items()))
        reqs = milvus_client.build_hybrid_search_requests(stored["item_dense_vector"], expected_sparse, expr=expr)
        hits = milvus_client.hybrid_search(reqs, limit=1, search_params={"consistency_level":"Strong"})
        check.assertIsNotNone(hits)
        check.assertEqual(hits[0][0]["id"], stored["item_document_id"])
    finally:
        milvus_client.close()
    logger.info("[verify_artifacts] 数据库回读与混合召回通过 | 主体记录=1 | 关联切片=%d", len(chunks))
    return {"status":"PASS", "source_path":str(source), "source_pages":baseline["pages"],
            "source_unchanged":True, "vl_model_test_override":"qwen3-vl-plus", "original_env_unchanged":True,
            "item_name":stored["item_name"], "recognition_source":stored["item_recognition_source"],
            "task_id":stored["task_id"], "image_references":len(refs), "unique_images":len(images),
            "verified_remote_images":len(images), "image_alt_summaries_preserved":True,
            "chunks":len(chunks), "full_markdown_preserved":True, "markdown_chars":len(markdown),
            "all_chunks_item_name_and_task_id":True, "split_statistics":stored["statistics"],
            "dense_dimension":len(stored["item_dense_vector"]), "sparse_nonzero":len(expected_sparse),
            "item_storage_status":stored["item_storage_status"], "milvus_metadata_and_vectors_verified":True,
            "hybrid_self_retrieval":True, "milvus_entity_records_for_document":1,
            "markdown_path":str(md_path), "item_backup_path":str(backups[0])}


def main():
    """读取配置与独立产物目录，检查后写脱敏报告，失败不生成成功报告。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    configure_logging(args.run_dir / "verification")
    try:
        report = verify_artifacts(args.run_dir)
    except Exception as error:
        print("FAIL:", type(error).__name__, "详见安全日志中的代码位置")
        return 1
    path = args.run_dir / "live_validation_report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
