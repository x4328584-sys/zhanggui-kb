# insert_auto_chunks

实现位置：`kb/import_process/milvus_auto_import.py`。

## 输入

客户端、预检结果和配置；必须绑定同一候选版本。

## 输出

list[DocumentChunk]，每片新增 pk，chunk_id/source_chunk_id 保持源编号。

## 流程

逐批插入，无提交 pk；校验回执数量和唯一性；将 ID 绑定到副本 pk；按版本回读比对。

## 日志

各批开始/进度/完成、回读成功、失败类型位置、耗时。

## 验证

真实 protobuf 回执、错误回执、第二批失败、重复导入、输入不变。
