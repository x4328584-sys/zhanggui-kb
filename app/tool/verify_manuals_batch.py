"""只读验收手册批次：生效数量、源编号唯一性、原有文档身份及指纹。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from kb.import_process.item_services import load_item_config
from kb.milvus_client import _sdk_operation, milvus_client
from kb.milvus_versions import VersionRegistry
from workflow_logging import configure_logging, logger

_FIELDS = ["pk", "item_name", "file_title", "document_id", "source_chunk_id", "metadata", "content"]
_LIMITATIONS = [
    "批次文件核对生效记录数量、文档身份及源切片编号唯一性；原基线文档另核对已确认算法的内容指纹。",
    "合法同名重导入报告 replacement，不要求新内容指纹等于旧指纹；向量、图片及检索质量不在验收范围内。",
    "结果对应 VersionRegistry.search_filter 读事务期间的生效版本快照。",
]


class ReadOnlyVersionRegistry(VersionRegistry):
    """只读连接现有版本表，复用原 search_filter，不建表、不登记、不发布。"""

    def __init__(self, settings):
        self.settings = settings
        path = Path(settings.milvus_version_db).expanduser()
        self.path = (path if path.is_absolute() else ROOT / path).resolve(strict=True)
        self.scope = sha256(json.dumps([
            settings.milvus_uri.rstrip("/"), settings.milvus_database,
            settings.milvus_chunk_collection,
        ]).encode()).hexdigest()

    @contextmanager
    def transaction(self, mode=""):
        if mode:
            raise ValueError("read_only_transaction_required")
        with _sdk_operation("manual_batch_readonly_registry"):
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True,
                                 timeout=30, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                db.execute("PRAGMA query_only=ON")
                db.execute("BEGIN")
                if db.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
                    raise ValueError("registry_journal_mode_invalid")
                if not db.execute("SELECT 1 FROM scopes WHERE scope=?", (self.scope,)).fetchone():
                    raise ValueError("registry_scope_missing")
                invalid = db.execute("""SELECT COUNT(*) FROM active a
                    LEFT JOIN versions v ON a.version=v.version WHERE a.scope=? AND
                    (v.version IS NULL OR v.scope!=a.scope OR v.item!=a.item OR v.status!='active')""",
                    (self.scope,)).fetchone()[0]
                if invalid:
                    raise ValueError("registry_active_pointer_invalid")
                yield db
            finally:
                db.rollback()
                db.close()


def read_active_records(client, registry) -> list[dict]:
    """保持生效版本读锁，强一致分页读取后只保留验收所需标量字段。"""
    started = time.monotonic()
    rows, seen = [], set()
    logger.info("[manual_batch_verify_read] 开始读取生效切片")
    with registry.search_filter() as expr, _sdk_operation("manual_batch_verify_read"):
        iterator = client.query_iterator(
            registry.settings.milvus_chunk_collection, filter=expr,
            output_fields=_FIELDS, batch_size=512, consistency_level="Strong",
            timeout=registry.settings.timeout,
        )
        try:
            while batch := iterator.next():
                for row in batch:
                    if not isinstance(row, dict) or any(field not in row for field in _FIELDS):
                        raise ValueError("active_record_fields_missing")
                    if (type(row["pk"]) is not int or not 0 <= row["pk"] < 2**63
                            or row["pk"] in seen):
                        raise ValueError("active_record_primary_key_invalid")
                    if any(not isinstance(row[field], str) or not row[field].strip()
                           for field in ("item_name", "file_title", "document_id", "source_chunk_id")):
                        raise ValueError("active_record_identity_invalid")
                    if not isinstance(row["metadata"], dict):
                        raise ValueError("active_record_metadata_invalid")
                    if not isinstance(row["content"], str):
                        raise ValueError("active_record_content_invalid")
                    key = row["metadata"].get("batch_document_key")
                    if key is not None and (not isinstance(key, str)
                                             or not re.fullmatch(r"[0-9a-f]{64}", key)):
                        raise ValueError("active_record_batch_identity_invalid")
                    seen.add(row["pk"])
                    fingerprint = sha256((row["source_chunk_id"] + "\n" + row["content"]).encode()).hexdigest()
                    rows.append({field: row[field] for field in _FIELDS if field not in {"metadata", "content"}}
                                | {"batch_document_key": key, "chunk_content_fingerprint": fingerprint})
                logger.info("[manual_batch_verify_read] 分页进度 | 已读取切片=%d | 耗时=%.1fs",
                            len(rows), time.monotonic() - started)
        finally:
            iterator.close()
    logger.info("[manual_batch_verify_read] 读取完成 | 切片=%d | 耗时=%.1fs",
                len(rows), time.monotonic() - started)
    return rows


def _validate_inputs(manifest, baseline):
    if (not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list)
            or not manifest["files"] or not isinstance(baseline, dict)
            or not isinstance(baseline.get("documents"), list)):
        raise ValueError("verification_input_invalid")
    indices = set()
    for row in manifest["files"]:
        if (not isinstance(row, dict) or type(row.get("index")) is not int or row["index"] < 1
                or row["index"] in indices or not isinstance(row.get("filename"), str)
                or not row["filename"].strip() or not isinstance(row.get("status"), str)):
            raise ValueError("manifest_file_identity_invalid")
        indices.add(row["index"])
        if row["status"] == "completed" and (
            not isinstance(row.get("batch_document_key"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["batch_document_key"])
            or type(row.get("chunks")) is not int or row["chunks"] < 1
            or not isinstance(row.get("item_name"), str) or not row["item_name"].strip()
        ):
            raise ValueError("completed_file_identity_invalid")
    identities = set()
    for doc in baseline["documents"]:
        if (not isinstance(doc, dict) or any(not isinstance(doc.get(field), str)
                or not doc[field].strip() for field in ("item_name", "file_title", "document_id"))
                or type(doc.get("chunks")) is not int or doc["chunks"] < 1
                or not isinstance(doc.get("content_fingerprint"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", doc["content_fingerprint"])):
            raise ValueError("baseline_document_invalid")
        identity = (doc["item_name"], doc["file_title"], doc["document_id"])
        if identity in identities:
            raise ValueError("baseline_document_duplicate")
        identities.add(identity)


def analyze_records(manifest: dict, baseline: dict, records: list[dict]) -> dict:
    """纯函数核对批次及基线，不修改清单、记录或传入工作流状态。"""
    _validate_inputs(manifest, baseline)
    by_key, by_identity = defaultdict(list), defaultdict(list)
    for row in records:
        by_key[row.get("batch_document_key")].append(row)
        by_identity[(row["item_name"], row["file_title"], row["document_id"])].append(row)
    completed = [row for row in manifest["files"] if row["status"] == "completed"]
    key_counts = Counter(row["batch_document_key"] for row in completed)
    source_counts = Counter(row["source_chunk_id"] for row in records)
    duplicate_source_ids = sum(count > 1 for count in source_counts.values())
    duplicate_extra_records = sum(count - 1 for count in source_counts.values() if count > 1)
    files, verified_keys = [], set()
    for row in manifest["files"]:
        actual = by_key.get(row.get("batch_document_key"), []) if row.get("batch_document_key") else []
        result = {"index": row["index"], "filename": row["filename"],
                  "manifest_status": row["status"], "expected_chunks": row.get("chunks"),
                  "active_chunks": len(actual), "issues": []}
        if row["status"] != "completed":
            result["status"] = "incomplete"
        else:
            checks = [
                (not actual, "missing_active_document"),
                (len(actual) != row["chunks"], "chunk_count_mismatch"),
                (key_counts[row["batch_document_key"]] != 1, "duplicate_manifest_document"),
                (any(record["item_name"] != row["item_name"] for record in actual), "item_name_mismatch"),
                (len({(record["item_name"], record["file_title"], record["document_id"])
                      for record in actual}) > 1, "multiple_document_identities"),
                (len({record["source_chunk_id"] for record in actual}) != len(actual),
                 "duplicate_source_chunk_id"),
            ]
            result["issues"] = [name for failed, name in checks if failed]
            result["status"] = "verified" if not result["issues"] else "failed"
            if result["status"] == "verified":
                verified_keys.add(row["batch_document_key"])
        files.append(result)
        logger.info("[manual_batch_verify_file] 文件=%d | 状态=%s | 预期=%s | 生效=%d | 问题=%d",
                    row["index"], result["status"], row.get("chunks"), len(actual), len(result["issues"]))
        if result["status"] != "verified":
            logger.warning("[manual_batch_verify_file] 文件未通过最终验收 | 文件=%d | 状态=%s",
                           row["index"], result["status"])

    baseline_results = []
    for doc in baseline["documents"]:
        actual = by_identity.get((doc["item_name"], doc["file_title"], doc["document_id"]), [])
        fingerprint = sha256("\n".join(sorted(row["chunk_content_fingerprint"] for row in actual)).encode()).hexdigest()
        replacement_rows = [row for row in records if row.get("batch_document_key") in verified_keys
                            and row["item_name"] == doc["item_name"] and row["file_title"] == doc["file_title"]]
        replacements = {row["batch_document_key"] for row in replacement_rows}
        # 已核对通过的本批次同名文件即为显式重导入，包含 document_id 沿用的情况。
        if replacements and (not actual or all(row.get("batch_document_key") in replacements for row in actual)):
            status = "replacement"
        elif len(actual) == doc["chunks"]:
            status = "retained" if fingerprint == doc["content_fingerprint"] else "fingerprint_mismatch"
        elif not actual:
            status = "missing"
        else:
            status = "count_mismatch"
        baseline_results.append({
            "item_name": doc["item_name"], "file_title": doc["file_title"],
            "expected_chunks": doc["chunks"], "original_identity_active_chunks": len(actual),
            "status": status, "replacement_active_chunks": len(replacement_rows),
            "replacement_file_indices": [row["index"] for row in completed
                                         if row["batch_document_key"] in replacements],
            "content_fingerprint_checked": status != "replacement",
            "content_fingerprint_matches": (fingerprint == doc["content_fingerprint"])
                                           if status != "replacement" else None,
        })
    totals = {
        "manifest_files": len(files), "completed_files": len(completed),
        "verified_files": sum(row["status"] == "verified" for row in files),
        "incomplete_files": sum(row["status"] == "incomplete" for row in files),
        "failed_files": sum(row["status"] == "failed" for row in files),
        "missing_completed_files": sum("missing_active_document" in row["issues"] for row in files),
        "expected_completed_chunks": sum(row["chunks"] for row in completed),
        "active_completed_chunks": sum(len(by_key.get(key, [])) for key in key_counts),
        "active_total_chunks": len(records), "duplicate_source_chunk_ids": duplicate_source_ids,
        "duplicate_source_extra_records": duplicate_extra_records,
        "baseline_documents": len(baseline_results),
        "baseline_retained": sum(row["status"] == "retained" for row in baseline_results),
        "baseline_replacements": sum(row["status"] == "replacement" for row in baseline_results),
        "baseline_failed": sum(row["status"] not in {"retained", "replacement"} for row in baseline_results),
    }
    passed = not any(totals[key] for key in (
        "incomplete_files", "failed_files", "duplicate_source_chunk_ids", "baseline_failed"))
    logger.info("[manual_batch_verify_analyze] 核对完成 | 通过文件=%d/%d | 重复源编号=%d | 基线保留=%d | 重导入替换=%d | 基线失败=%d",
                totals["verified_files"], len(files), duplicate_source_ids,
                totals["baseline_retained"], totals["baseline_replacements"], totals["baseline_failed"])
    return {"schema_version": 1, "status": "passed" if passed else "failed", "passed": passed,
            "verification_scope": "active_counts_identity_and_baseline_fingerprints", "totals": totals,
            "files": files, "baseline": baseline_results, "limitations": list(_LIMITATIONS), "errors": []}


def write_reports(output_dir: Path, report: dict) -> tuple[Path, Path]:
    """原子写入脱敏 JSON 及简洁 Markdown，不序列化原始记录与身份键。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    totals = report.get("totals", {})
    lines = ["# 手册批次最终验收", "", f"- 结论：{'通过' if report['passed'] else '未通过'}",
             f"- 验收时间：{report['verified_at']}", f"- 耗时：{report['elapsed_seconds']} 秒"]
    if totals:
        lines.extend([
            f"- 清单完成：{totals['completed_files']}/{totals['manifest_files']}；实际核验通过：{totals['verified_files']}。",
            f"- 未完成：{totals['incomplete_files']}；完成但缺失：{totals['missing_completed_files']}；完成但核验失败：{totals['failed_files']}。",
            f"- 本批完成文件：预期 {totals['expected_completed_chunks']} 片，生效 {totals['active_completed_chunks']} 片；全库生效 {totals['active_total_chunks']} 片。",
            f"- 重复源切片编号：{totals['duplicate_source_chunk_ids']} 个，额外记录 {totals['duplicate_source_extra_records']} 条。",
            f"- 基线：保留 {totals['baseline_retained']} 份，重导入替换 {totals['baseline_replacements']} 份，异常 {totals['baseline_failed']} 份。",
        ])
        problems = [row for row in report["files"] if row["status"] != "verified"]
        if problems:
            lines.extend(["", "需处理文件：", ""])
            lines.extend(f"- 文件 {row['index']}：{row['status']}；生效 {row['active_chunks']} 片。"
                         for row in problems)
        if report["baseline"]:
            lines.extend(["", "基线文档：", ""])
            for row in report["baseline"]:
                title = row["file_title"].replace("\r", " ").replace("\n", " ").replace("`", "'")
                lines.append(f"- `{title}`：{row['status']}；原身份生效 {row['original_identity_active_chunks']} 片。")
    if report["errors"]:
        lines.extend(["", "验收错误：", ""])
        for error in report["errors"]:
            lines.append(f"- {error['type']}；位置：{', '.join(error['locations'])}。")
    lines.extend(["", "验收范围与限制：", ""] + [f"- {value}" for value in report["limitations"]])
    targets = [output_dir / "verification.json", output_dir / "verification.md"]
    contents = [json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), "\n".join(lines) + "\n"]
    for path, content in zip(targets, contents, strict=True):
        partial = path.with_suffix(path.suffix + ".part")
        try:
            with partial.open("w", encoding="utf-8") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            partial.replace(path)
        finally:
            partial.unlink(missing_ok=True)
    logger.info("[manual_batch_verify_report] 验收报告已保存 | JSON=%s | Markdown=%s", *targets)
    return tuple(targets)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="批次 manifest.json")
    parser.add_argument("--baseline", type=Path, help="默认使用清单同目录 baseline.json")
    parser.add_argument("--output-dir", type=Path, help="默认将报告写入清单所在目录")
    args = parser.parse_args(argv)
    manifest_path = args.manifest.expanduser().resolve()
    baseline_path = (args.baseline or manifest_path.parent / "baseline.json").expanduser().resolve()
    output_dir = (args.output_dir or manifest_path.parent).expanduser().resolve()
    configure_logging(output_dir)
    started = time.monotonic()
    logger.info("[manual_batch_final_verify] 开始 | 验收范围=生效数量、身份与基线指纹")
    report = {"schema_version": 1, "status": "error", "passed": False,
              "verification_scope": "active_counts_identity_and_baseline_fingerprints", "limitations": list(_LIMITATIONS),
              "errors": []}
    exit_code = 2
    try:
        raw_manifest = manifest_path.read_bytes()
        raw_baseline = baseline_path.read_bytes()
        manifest = json.loads(raw_manifest.decode("utf-8-sig"))
        baseline = json.loads(raw_baseline.decode("utf-8-sig"))
        _validate_inputs(manifest, baseline)
        load_dotenv(ROOT / ".env", override=False)
        settings = load_item_config()
        registry = ReadOnlyVersionRegistry(settings)
        records = read_active_records(milvus_client.get_client(settings), registry)
        report = analyze_records(manifest, baseline, records)
        if manifest_path.read_bytes() != raw_manifest or baseline_path.read_bytes() != raw_baseline:
            raise ValueError("verification_inputs_changed_during_read")
        exit_code = 0 if report["passed"] else 1
    except Exception as error:
        locations = [f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                     for frame in traceback.extract_tb(error.__traceback__)]
        report.update(status="error", passed=False)
        report["errors"].append({"type": type(error).__name__, "locations": locations})
        logger.error("[manual_batch_final_verify] 失败 | 异常类型=%s | 位置=%s", type(error).__name__, " -> ".join(locations))
    finally:
        try:
            milvus_client.close()
        except Exception as error:
            locations = [f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                         for frame in traceback.extract_tb(error.__traceback__)]
            report.update(status="error", passed=False)
            report["errors"].append({"type": type(error).__name__, "locations": locations})
            exit_code = 2
            logger.error("[manual_batch_final_verify] 关闭连接失败 | 异常类型=%s | 位置=%s",
                         type(error).__name__, " -> ".join(locations))
    report.update(verified_at=datetime.now().astimezone().isoformat(), elapsed_seconds=round(time.monotonic() - started, 2))
    write_reports(output_dir, report)
    logger.info("[manual_batch_final_verify] 结束 | 状态=%s | 耗时=%.1fs", report["status"], time.monotonic() - started)
    return exit_code


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        locations = [f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                     for frame in traceback.extract_tb(error.__traceback__)]
        print(f"验收失败 | 异常类型={type(error).__name__} | 位置={' -> '.join(locations)}", file=sys.stderr)
        raise SystemExit(2) from None
