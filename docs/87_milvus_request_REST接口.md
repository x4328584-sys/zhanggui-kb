# milvus_request

代码：`kb/import_process/item_services.py`。

仅支持 collections/has、create、describe 和 entities/upsert，自动带数据库和集合名称，要求业务 code=0。不会打印服务端可能包含敏感信息的原始 message。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
