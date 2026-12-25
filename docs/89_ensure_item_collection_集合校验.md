# ensure_item_collection

代码：`kb/import_process/item_services.py`。

集合不存在时创建；遇到并发创建或响应不确定时复查。核对已有集合归属指纹、字段类型、维度、容量、主键和索引。任何不匹配都拒绝使用，不删库重建。日志只记录校验结果。

索引期望值现在直接来自 item_collection_schema：BGE 为 Dense IP + Sparse IP，API 为 Dense COSINE + Sparse BM25。拒绝度量不匹配的旧集合，不自动修改已有索引；需要换集合名或另行迁移。tests/check_bge_adapter.py 覆盖 BGE 检查。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
