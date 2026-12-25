# build_milvus_string_in_filter

文件：`kb/milvus_filters.py`。

## 输入与输出

输入顶层字段名和字符串 list/tuple；输出 `field in ["value1", "value2"]`。
拒绝将裸字符串、set、生成器、None 或非字符串元素当成 IN 列表。

## 流程

校验字段名 → 逐项构造完整字面量 → 拼接固定 IN 表达式。
保留原始顺序及重复项，不原地修改列表。空列表生成 `field in []`，明确不匹配任何记录，
不能用空字符串取代空列表过滤条件，否则可能意外取消筛选。

```python
from kb.milvus_filters import build_milvus_string_in_filter
expr = build_milvus_string_in_filter("item_name", ["迅饶网关", '小米 "网关"'])
```

## 日志

INFO 生命周期、值数量和是否空列表；不记录每项内容或完整表达式。

## 验证

离线检查列表、元组、重复值、非法元素与输入不变；真实服务器验证两值仅命中对应两条，空 IN 返回空列表。

