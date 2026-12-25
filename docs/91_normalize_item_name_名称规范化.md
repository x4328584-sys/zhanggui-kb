# normalize_item_name

代码：`kb/import_process/node_item_name_recognition.py`。

输入实体字符串，做NFKC和空白统一；拒绝空、超过128字符或控制字符的名称。不会用于拼接数据库查询表达式，所有名称通过JSON编码传输。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
