# check_offline

文件：`tests/check_milvus_filters.py`。

## 输入与输出

无输入；失败抛测试断言或异常，成功打印 PASS 摘要。

## 流程

验证 13 类字符串的 JSON 字面量往返、全部 32 个 ASCII 控制字符、字段名与类型校验、IN 的空值语义及输入不变。
用模拟敏感标记捕获 DEBUG/INFO 日志，确认日志不含原始值。日志级别与处理器在 finally 中恢复。

## 日志

仅测试结果摘要及被测函数安全日志，不打印测试值。

## 验证

`.venv/Scripts/python.exe tests/check_milvus_filters.py` 已通过。离线结果不替代 Milvus 解析语义验证，实际读写见下一份说明。

