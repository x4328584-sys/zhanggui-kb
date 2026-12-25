# inspect_item_collection：只读主体集合检查

实现：`app/query_process/dialogue/alignment.py`。

## 输入与输出

输入已有 Milvus SDK 客户端和共享主体配置；返回实际 Dense 索引度量 `IP` 或 `COSINE`。

## 流程

读取 `MILVUS_COLLECTION` 的 schema，核对导入端 `item_collection_schema` 生成的模型指纹。要求字符串主键 id，以及 item_id/item_name 字符串、metadata JSON、dense FloatVector、sparse SparseFloatVector；维度必须和配置相同。核对 Dense IP/COSINE 与 Sparse IP 索引。

所有远程操作仅 `describe_collection`、`list_indexes`、`describe_index`。集合不存在、错误模型/维度/索引直接失败，不创建、加载、删除或重建集合，不把错误当成零命中。

## 日志与验证

使用 `_sdk_operation` 保持 SDK 错误日志脱敏及等待心跳，记录检查完成和索引度量。mock 验证维度、指纹、字段与索引不匹配时，在文本查询和模型编码之前终止。客户端 mock 只提供读取方法，未对真实集合做结构修改。
