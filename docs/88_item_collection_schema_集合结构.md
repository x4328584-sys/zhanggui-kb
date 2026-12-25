# item_collection_schema

代码：`kb/import_process/item_services.py`。

返回 Milvus REST v2 集合定义：稳定文档主键、主体ID/名称、文件标题与来源、主体和别名文本、关联切片ID元数据、Dense和Sparse字段。当前本地 BGE-M3 后端使用单位 Dense + 原始 Sparse，两者均使用 IP 索引，不启用 BM25 函数。可选 API 后端仍使用 Dense COSINE、服务端中文分析器生成 BM25 Sparse。

description 放在创建请求顶层，记录模型/维度/预处理的指纹以避免混用；BGE 指纹加入 dense-l2-ip_sparse-native-ip 策略，避免沿用旧 COSINE 集合。该函数为纯配置构造，不输出数据；调用方记录集合检查结果。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。

BGE 后端的双 IP 与旧度量拒绝验证见 tests/check_bge_adapter.py。
