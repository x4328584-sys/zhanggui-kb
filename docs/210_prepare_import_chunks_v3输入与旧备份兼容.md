# prepare_import_chunks

实现位置：`kb/import_process/milvus_auto_import.py`。

## 输入

WorkflowState 与 ItemRecognitionConfig；旧整数 chunk_id 必须同时有 source_chunk_id。

## 输出

深拷贝 chunks、待插入 records、dimension、item_name；records 不携带 pk。

## 流程

检查源编号唯一且一致，删除副本中的旧 pk，将 chunk_id 统一为源字符串，补齐 file_title；复用全文容量和双向量校验。记录顺序以 file_title/item_name/content 开始。

## 日志

开始、预检数量/维度、耗时和失败类型/位置；不输出正文向量。

## 验证

旧备份、重复导入、输入不变、源编号冲突拒绝测试。
