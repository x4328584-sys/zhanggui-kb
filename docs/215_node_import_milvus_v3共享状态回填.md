# node_import_milvus

实现位置：`kb/import_process/node_import_milvus.py`。

## 输入

WorkflowState；可选 settings/output_dir/client 保持参数兼容。

## 输出

局部更新：chunks[].pk、chunk_storage_record_ids、版本号、统计、备份路径。

## 流程

预检→v3环境准备→候选登记→插入与回读→备份→发布；chunk_storage_record_ids 从 pk 收集。旧版本保护及事务切换逻辑保持。

## 日志

五阶段、结果数量、输出位置、耗时与失败；不记录正文。

## 验证

8组版本发布故障测试；真实34片 v3入库核验。
