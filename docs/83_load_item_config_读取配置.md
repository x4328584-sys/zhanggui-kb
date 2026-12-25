> 2026-10-10 版本发布更新：新增读取 MILVUS_VERSION_DB 和 MILVUS_VERSION_RETENTION_SECONDS。相对版本路径由 VersionRegistry 解析到项目根目录，默认 .local/milvus_versions.sqlite3 和3600秒。无额外依赖。验证环境映射和非法保留期。

# load_item_config

最新 AutoID 核心节点将 MILVUS_CHUNK_COLLECTION 缺省值调整为 zhanggui_chunks_bge_m3_auto_v2，并同步 .env/.env.example；旧手动主键集合保留。批大小和其他配置不变。后文旧默认集合名为历史说明，当前验收见文档 186。

切片入库新增读取 MILVUS_CHUNK_COLLECTION（默认 zhanggui_chunks_bge_m3_v1）和 MILVUS_CHUNK_BATCH_SIZE（默认 32）。使用现有 MILVUS_URI/TOKEN/DATABASE，不改变主体集合设置，详见文档 169。

新增读取 `BGE_M3_CHUNK_MAX_LENGTH`，缺省或空值为 2048，转换为整数后由配置对象校验。`BGE_M3_MAX_LENGTH` 继续供主体编码使用，`BGE_M3_BATCH_SIZE` 同时控制切片批大小。读取过程中不打印环境变量值或密钥；配置和独立长度校验见 `tests/check_chunk_embeddings.py` 与文档 161。

代码：`kb/import_process/item_services.py`。

读取环境变量并复用已有文本模型配置。ITEM_LLM_* 非空值覆盖共享 OPENAI 配置；Embedding 配置独立，不猜测模型或跨服务复用密钥。返回不可变配置，不写共享状态。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
