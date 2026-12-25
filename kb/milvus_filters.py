"""Milvus 字符串过滤工具：原始值转为完整字面量，不处理完整表达式或 LIKE 模式。"""

import json
import re

from workflow_logging import logger, log_step


_RESERVED_FIELDS = frozenset({
    "and", "or", "not", "in", "like", "exists", "true", "false", "null", "is",
    "text_match", "phrase_match", "random_sample", "interval", "iso", "minimum_should_match",
    "json_contains", "json_contains_all", "json_contains_any", "array_contains",
    "array_contains_all", "array_contains_any", "array_length", "st_equals", "st_touches",
    "st_overlaps", "st_crosses", "st_contains", "st_intersects", "st_within", "st_dwithin",
})


def escape_milvus_string(value: str) -> str:
    """返回带双引号的 Milvus 字符串字面量，调用者不再额外添加引号。

    保留原始中文、空白、大小写与 Unicode，不 strip 或归一化。
    仅用于字符串值；不可用于字段名、完整表达式或 LIKE 通配符转义。
    """
    if not isinstance(value, str):
        raise TypeError("Milvus 字符串值必须为 str")
    # 孤立代理码点不能经 UTF-8/gRPC 传输；避免在远程调用时才失败。
    if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("Milvus 字符串包含无效 Unicode 代理码点")
    result = json.dumps(value, ensure_ascii=False)
    logger.debug("[escape_milvus_string] 字符串字面量构建完成 | 输入字符数=%d | 输出字符数=%d",
                 len(value), len(result))
    return result


def validate_milvus_field_name(field_name: str) -> str:
    """校验简单顶层字段名；不接受任意表达式、JSON 路径或保留字。"""
    if (not isinstance(field_name, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,254}", field_name)
            or field_name.lower() in _RESERVED_FIELDS):
        raise ValueError("Milvus 字段名必须为非保留的简单标识符")
    logger.debug("[validate_milvus_field_name] 字段名校验通过")
    return field_name


@log_step
def build_milvus_string_eq_filter(field_name: str, value: str) -> str:
    """构建 field == string 条件；只接收原始值，不接收预转义字符串。"""
    field = validate_milvus_field_name(field_name)
    result = f"{field} == {escape_milvus_string(value)}"
    logger.info("[build_milvus_string_eq_filter] 等值条件已构建 | 值数量=1")
    return result


@log_step
def build_milvus_string_in_filter(field_name: str, values: list[str] | tuple[str, ...]) -> str:
    """构建 field in [strings]；空列表生成 in []，语义为不匹配任何记录。"""
    field = validate_milvus_field_name(field_name)
    if not isinstance(values, (list, tuple)):
        raise TypeError("Milvus IN 条件值必须为字符串列表或元组")
    literals = [escape_milvus_string(value) for value in values]
    result = f"{field} in [{', '.join(literals)}]"
    logger.info("[build_milvus_string_in_filter] IN 条件已构建 | 值数量=%d | 空列表=%s",
                len(literals), not literals)
    return result
