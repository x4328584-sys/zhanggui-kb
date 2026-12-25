# embed_item_name

代码：`kb/import_process/item_services.py`。

请求兼容 /embeddings 接口，输入主体及别名文本。响应必须包含一个 index=0 的向量，严格核对配置维度、有限数值、非零、float32范围。不硬截断、不构造假向量。日志包含开始、完成、耗时和维度。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
