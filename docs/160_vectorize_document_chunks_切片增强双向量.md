# vectorize_document_chunks：切片增强双向量

代码：`kb/import_process/chunk_embeddings.py`。

## 输入与输出

输入为非空切片列表、识别后的 `item_name` 和 `ItemRecognitionConfig`。切片须为字典，具有唯一、非空 `chunk_id`；正文在各批次内校验。

返回局部状态更新：深复制的 `chunks`、`chunk_embedding_status`、`chunk_embedding_stats` 和 `chunk_embedding_failed_ids`。成功切片新增 `dense_vector`（浮点列表）与 `sparse_vector`（Python int 到 float 的字典）。原切片、嵌套元数据及配置均不原地修改。

## 流程

1. 按 `BGE_M3_BATCH_SIZE` 分批；每片输入文本严格为 `item_name + "\n" + content`。
2. 复用现有 BGE-M3 模型缓存，使用独立的 `BGE_M3_CHUNK_MAX_LENGTH` 长度限制。
3. 每批调用 `encode_bge_texts`，校验整批行数、维度、数值与类型。所有结果通过后才绑定到该批切片副本，避免部分绑定和数量不匹配被忽略。
4. 单批异常时保留该批原数据，记录失败 ID，继续下一批。全部成功为 complete，部分成功为 partial，全部失败为 failed。
5. 稠密向量保持单位化；稀疏向量保留模型原生权重，不额外做 L2 归一化。

失败批次若原来已有向量字段，也会原样保留；判断本次成功必须查看状态、统计与失败 ID，不能仅检查向量字段是否存在。JSON 对象键会转成字符串，重新加载后用于 Milvus 前须通过既有序列化适配恢复整数索引。

超过长度限制会使所在批次失败，不静默截断。普通显存不足异常按批处理，但不自动缩小批次或重试；进程中断不吞掉。本函数只生成和绑定切片向量，不写切片 Milvus 集合。

## 日志

INFO：函数开始/完成、批次编号、数量、进度、耗时、最终成功/失败数与状态。ERROR：异常类型和代码位置。WARNING：保留失败批次并继续。日志不含正文、模型响应、向量或密钥。

## 验证

`tests/check_chunk_embeddings.py` 覆盖文本拼接、分批绑定、不修改输入、中间批次失败后继续、结果数量不匹配、无效正文、全部失败、旧向量保留和日志脱敏。真实 35 切片结果见 `164_35切片增强向量实测.md`。
