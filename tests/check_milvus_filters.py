"""字符串过滤工具测试；--live 在唯一临时集合验证并清理，不改动业务集合。"""

import argparse
import io
import json
import logging
from pathlib import Path
import sys
from unittest import TestCase

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kb.milvus_filters import (
    escape_milvus_string, validate_milvus_field_name,
    build_milvus_string_eq_filter, build_milvus_string_in_filter,
)
from workflow_logging import logger, log_step


SAMPLES = ["", "中文主体😀", '双引号"与单引号\'', "C:\\资料\\文档\\", "line1\nline2\r\tend",
           "\b\f\x00\x01\x1f", r"字面量\n\u4e2d", '" or id != "', "100%_literal",
           "  保留空白  ", "e\u0301", "换行分隔\u2028\u2029", "尾部\\\""]


def check_offline():
    """验证完整字面量往返、表达式边界、类型限制和日志不记录值。"""
    check = TestCase()
    for value in SAMPLES:
        literal = escape_milvus_string(value)
        check.assertEqual(json.loads(literal), value)
        check.assertTrue(literal.startswith('"') and literal.endswith('"'))
        check.assertFalse(any(ord(c) < 32 for c in literal))
        check.assertEqual(json.loads(build_milvus_string_eq_filter("item_name", value).split(" == ", 1)[1]), value)
    # 一次处理全部 ASCII 控制字符，避免只检查常见 \n/\t。
    controls = "".join(chr(n) for n in range(32))
    check.assertEqual(json.loads(escape_milvus_string(controls)), controls)
    original = list(SAMPLES)
    check.assertEqual(json.loads(build_milvus_string_in_filter("item_name", SAMPLES).split(" in ", 1)[1]), SAMPLES)
    check.assertEqual(SAMPLES, original)
    check.assertEqual(build_milvus_string_in_filter("item_name", []), "item_name in []")
    check.assertEqual(build_milvus_string_in_filter("item_name", ("x", "x")), 'item_name in ["x", "x"]')
    for value in (None, 123, True, [], b"value"):
        with check.assertRaises(TypeError):
            escape_milvus_string(value)
    for value in ("\ud800", "bad\udfff"):
        with check.assertRaises(ValueError):
            escape_milvus_string(value)
    for field in ("", 'item_name or id != ""', 'metadata["name"]', "item.name", " name", "a\n", "中文", "a"*256, "AND", "like", None):
        with check.assertRaises(ValueError):
            validate_milvus_field_name(field)
    check.assertEqual(validate_milvus_field_name("_item_name2"), "_item_name2")
    for values in ("string", {"x"}, None, [None], [1]):
        with check.assertRaises(TypeError):
            build_milvus_string_in_filter("item_name", values)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    previous = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        marker = 'PRIVATE_VALUE_"\\\n'
        build_milvus_string_eq_filter("item_name", marker)
        build_milvus_string_in_filter("item_name", [marker])
        check.assertNotIn("PRIVATE_VALUE", stream.getvalue())
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous)
    print("PASS: literal round trips, control characters, Unicode, quote/backslash boundaries, eq/in, empty list, input validation, safe logs")


@log_step
def check_live():
    """真实存储特殊字符串后验证 eq/in 精确匹配，finally 清理本次临时集合。"""
    import uuid
    from dotenv import load_dotenv
    from pymilvus import DataType
    from kb.milvus_client import get_milvus_client, milvus_client, _sdk_operation

    load_dotenv(ROOT / ".env", override=False)
    name = "zhanggui_escape_probe_" + uuid.uuid4().hex
    created = False
    with _sdk_operation("milvus_string_filter_check"):
        try:
            client = get_milvus_client()
            if client.has_collection(name, timeout=30):
                raise RuntimeError("Unexpected existing test collection")
            schema = client.create_schema(auto_id=False, enable_dynamic_field=False)
            schema.add_field("id", DataType.INT64, is_primary=True)
            schema.add_field("label", DataType.VARCHAR, max_length=2048)
            schema.add_field("vector", DataType.FLOAT_VECTOR, dim=2)
            indexes = client.prepare_index_params()
            indexes.add_index("vector", index_type="AUTOINDEX", metric_type="COSINE")
            client.create_collection(name, schema=schema, index_params=indexes, consistency_level="Strong", timeout=60)
            created = True
            # 加入普通记录，确保形似注入的字符串不会把其他记录也匹配出来。
            records = [{"id": i, "label": value, "vector": [1., 0.]} for i, value in enumerate(SAMPLES)]
            client.insert(name, records, timeout=30)
            for index, value in enumerate(SAMPLES):
                rows = client.query(name, filter=build_milvus_string_eq_filter("label", value),
                                    output_fields=["id"], limit=len(SAMPLES)+1, timeout=30)
                if len(rows) != 1 or rows[0]["id"] != index:
                    raise AssertionError("String literal differs from stored original value")
                false_rows = client.query(name, filter=build_milvus_string_eq_filter("label", value + "__different"),
                                          output_fields=["id"], limit=len(SAMPLES)+1, timeout=30)
                if false_rows:
                    raise AssertionError("Unequal value unexpectedly matched")
                logger.info("[check_live] 转义往返验证进度=%d/%d", index+1, len(SAMPLES))
            matched = client.query(name, filter=build_milvus_string_in_filter("label", [SAMPLES[1], SAMPLES[7]]),
                                   output_fields=["id"], limit=len(SAMPLES)+1, timeout=30)
            empty = client.query(name, filter=build_milvus_string_in_filter("label", []),
                                 output_fields=["id"], limit=1, timeout=30)
            if {row["id"] for row in matched} != {1, 7} or empty:
                raise AssertionError("IN filter semantics failed")
            return {"status": "PASS", "business_collections_unchanged": True, "literal_cases": len(SAMPLES),
                    "unequal_cases": len(SAMPLES), "in_match": True, "empty_in_no_match": True}
        finally:
            try:
                if created:
                    client.drop_collection(name, timeout=30)
                    logger.info("[check_live] 本次专用临时集合已清理")
            finally:
                milvus_client.close()


def main():
    """默认离线检查；--live 增加唯一临时集合读写检查及脱敏报告。"""
    from workflow_logging import configure_logging
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    check_offline()
    if args.live:
        import uuid
        configure_logging(ROOT / "outputs/deployment")
        try:
            report = check_live()
        except Exception as error:
            print("FAIL:", type(error).__name__, "see safe log for code locations")
            return 1
        path = ROOT / "outputs/deployment" / ("milvus_filters_" + uuid.uuid4().hex + ".json")
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("PASS:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
