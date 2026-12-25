# query_item_entities：标准名与别名只读查询

实现：`app/query_process/dialogue/alignment.py`。

## 输入与输出

输入客户端、共享配置、待对齐名以及 exact/alias 方式；返回 `(最多3个主体, 是否触及64条读取上限)`。

## 流程

标准名使用 `item_name == 安全字符串字面量`；别名使用固定 JSON 路径 `json_contains(metadata["aliases"], 安全字符串字面量)`。所有用户值经共享 Milvus 转义工具处理，不能拼入动态字段或表达式。

使用 Strong 一致性、最多 64 条记录和固定输出字段；随后标准化、按 item_id 去重。同一名称精确匹配唯一主体且未触及上限时可以确认；别名匹配多个标准主体时保留候选。读取达到上限可能隐藏其他主体，因此保守要求确认，不假定余下数据不存在。

JSON 数组匹配遵循 [Milvus JSON 字段文档](https://milvus.io/docs/use-json-fields.md)。这里只读已存在的 aliases，不扫描整库、不构建新索引。

## 日志与验证

仅记录方式、数量及是否触及上限；SDK 安全日志不会打印表达式。mock 验证引号/反斜杠的转义、JSON 路径固定、歧义别名、读数封顶及成功精确查询不加载模型。
