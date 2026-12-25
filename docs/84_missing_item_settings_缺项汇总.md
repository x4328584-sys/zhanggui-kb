# missing_item_settings

代码：`kb/import_process/item_services.py`。

输入配置，返回缺失字段名称列表，不含值。Milvus 默认 database=default、collection=zhanggui_items_v1；token 仅在服务启用鉴权时需要。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
