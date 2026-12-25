# save_import_backup

实现位置：`kb/import_process/node_import_milvus.py`。

## 输入

原 WorkflowState、局部 update、输出目录。

## 输出

独立目录下的 chunks.json。

## 流程

备份 schema_version=6；保存 pk 与稳定源 chunk_id；原子写入、fsync、替换；发布状态仍以 SQLite 为准，文件标记 prepared。

## 日志

候选备份位置、开始完成耗时和失败。

## 验证

核对备份主键集合；源备份字节不变。
