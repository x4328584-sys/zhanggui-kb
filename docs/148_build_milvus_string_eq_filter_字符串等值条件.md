# build_milvus_string_eq_filter

文件：`kb/milvus_filters.py`。

## 输入与输出

输入 `field_name: str` 与原始 `value: str`；输出 `field == "escaped value"`。

## 流程

先校验顶层字段名，再调用公共字符串转义函数，组合固定的 == 操作符。
空字符串合法，可查询实际存储的空字符串；None 不会自动转换成字符串。
没有远程调用，不修改传入数据。可直接作为混合搜索构建器的 `expr` 参数。

## 日志

INFO 开始/完成/耗时、值数量；校验失败记录异常类型和位置，不记录过滤表达式及原始值。

## 验证

离线往返验证及日志脱敏；13 种字符串经服务器真实存储后仅匹配自身记录，不匹配其他样本。
此前混合检索真实测试中的手工主键拼接已改用该函数，见 `tests/check_milvus_hybrid_live.py`。

