> 2026-10-10 版本发布更新：新增 milvus_version_db 非空字符串，默认 .local/milvus_versions.sqlite3；milvus_version_retention_seconds 为3600～31536000整数，拒绝bool。输入配置，输出不可变配置对象；错误立即ValueError，无凭据日志。验证在 check_milvus_versions.py。

# ItemRecognitionConfig.__post_init__

切片入库新增 milvus_chunk_collection 和 milvus_chunk_batch_size：集合名为合法标识符且不能与主体集合相同；批大小为 1～128 的严格整数。离线验证见 check_chunk_storage.py，配置关系见文档 169。

切片向量配置新增 `bge_chunk_max_length`，默认 2048，要求严格整数且在 16～8192 内。与主体 `bge_max_length=512` 独立，原配置保持不可变；非法值在推理前报错。验证见 `tests/check_chunk_embeddings.py`，状态与长度关系见文档 161。

代码：`kb/import_process/item_services.py`。

输入配置对象，验证前 K 片、上下文字符上限、温度、超时、重试次数、向量维度及服务 URL；允许缺少服务地址，便于分阶段测试。密钥字段不参与 repr。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
