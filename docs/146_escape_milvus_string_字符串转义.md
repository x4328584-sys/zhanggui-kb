# escape_milvus_string：Milvus 字符串转义

文件：`kb/milvus_filters.py`。

## 输入与输出

输入原始 `str`，输出**带外层双引号**的完整字符串字面量。调用方不要额外添加引号，也不要先手动转义。
非字符串抛 TypeError；无效 Unicode 代理码点抛 ValueError。

## 流程

校验类型和 Unicode → 使用 `json.dumps(value, ensure_ascii=False)` 编码 → 返回完整字面量。
双引号、反斜杠、换行、回车、制表符及其他 ASCII 控制字符会正确编码；中文和 Emoji 保留。
不会 strip、改变大小写、Unicode 归一化或丢弃空白。单引号在双引号字面量内可原样保留。

仅处理**字符串值**，不能用来转义字段名、整段表达式或任意操作符。用于等值和 IN 条件；
`LIKE` 中的 %、_ 是模式字符，本函数不负责 LIKE 的通配符语义。不能把转义后的内容写回原始入库字段。
重复调用会将第一次结果当作新原始值编码，不具备幂等性。

## 用法

```python
from kb.milvus_filters import escape_milvus_string, build_milvus_string_eq_filter

name = '网关 "专业版"'
expr = "item_name == " + escape_milvus_string(name)
# 推荐由构建函数同时校验字段名：
expr = build_milvus_string_eq_filter("item_name", name)
reqs = milvus_client.build_hybrid_search_requests(dense_vector, sparse_vector, expr=expr)
```

## 日志

底层函数仅 DEBUG 记录输入/输出字符数，不记录值；外层构建函数有 INFO 生命周期。
抛出的校验异常为固定消息，不嵌入原始输入。

## 验证

离线检查：`.venv/Scripts/python.exe tests/check_milvus_filters.py`。
实际服务器检查：同命令加 `--live`，使用唯一临时集合并在结束时清理。

2026-10-10：13 种特殊字符串逐项精确召回、13 项不同值均不匹配，IN 命中和空 IN 均通过。
覆盖引号、单引号、尾随反斜杠、控制字符、中文、Emoji、字面量反斜杠序列、空串、空白、形似表达式注入的字符串。
报告：`outputs/deployment/milvus_filters_3dd6c7bc5abf4f2a86bd495d54207fee.json`。
日志：`outputs/deployment/logs/workflow_20261010_195513_b3ce6c5d.log`。
业务集合未改动，临时集合已清理。

实现核对了当前服务器版本的 [Milvus 2.6.17 字符串语法](https://github.com/milvus-io/milvus/blob/v2.6.17/internal/parser/planparserv2/Plan.g4)，并以真实服务器存储/查询结果验证。

