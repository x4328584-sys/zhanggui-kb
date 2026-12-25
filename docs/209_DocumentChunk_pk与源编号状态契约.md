# DocumentChunk / WorkflowState

实现位置：`state.py`。

## 输入

节点共享状态中的 chunks；新切片仅有字符串 chunk_id。

## 输出

入库成功新增整数 pk；chunk_id 始终保持字符串；source_chunk_id 为兼容字段；chunk_storage_record_ids 保存数据库 pk。

## 流程

源编号用于切分、主体识别、向量失败定位，数据库主键用于回读与检索。旧备份在 prepare_import_chunks 中规范化，不在上游混用编号。

## 日志

此类型不执行日志；相关节点记录计数与阶段。

## 验证

tests/check_chunk_schema_v3.py；tests/check_main_graph.py
