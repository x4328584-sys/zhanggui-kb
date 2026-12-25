# upsert_item_record

代码：`kb/import_process/item_services.py`。

输入单文档主体记录，检查文本UTF-8容量及元数据大小，通过文档稳定主键upsert，要求回执确认1条且ID一致。相同文档重跑覆盖其关联；不同文档不会因同名主体相互覆盖。服务端BM25生成稀疏向量，客户端不传空Sparse。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
