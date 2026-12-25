# load_search_settings：查询模型配置读取

位置：`app/query_process/agent/nodes/node_search_embedding.py`。

## 输入与输出

无函数参数。从项目根 `.env` 和进程环境读取配置，返回新的 `ItemRecognitionConfig`。`load_dotenv(..., override=False)` 保留已有进程环境优先级，不改写配置文件。

## 流程

复用 `load_item_config`，要求 `ITEM_EMBEDDING_BACKEND=bge_m3`、`BGE_M3_MODEL_PATH` 和 `MILVUS_URI` 有效配置。读取相同的 `MILVUS_CHUNK_COLLECTION`、鉴权、数据库、超时及版本登记路径，保证查询指向导入使用的切片集合。

使用 `dataclasses.replace` 将返回配置的 `bge_max_length` 设为 `bge_chunk_max_length`。后者来自 `BGE_M3_CHUNK_MAX_LENGTH`，默认 2048 token；不采用主体名称编码默认的 512 token。编码器会先统计完整 token 数，超限报错，避免查询后半段被静默截断。

本函数只准备配置，不加载模型或验证远程连接；模型路径是否存在由实际模型加载检查。节点的 Top5 与 0.8/0.2 权重是实现常量，不是本函数新增的环境变量。

## 日志

`@log_step` 输出开始、完成、耗时与错误类型/位置；不打印配置对象、Milvus URI、令牌或其他密钥。

## 验证

离线替换 `load_dotenv` / `load_item_config`，核对返回配置为独立对象、原配置不变、查询长度与切片上限一致；错误 backend、缺失模型路径或 Milvus 地址应在外连之前失败。显式 stub 不应调用本函数。测试仅说明配置接线，不代表模型或数据库已可用。
