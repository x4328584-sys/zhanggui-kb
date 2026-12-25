# ensure_auto_chunk_collection

实现位置：`kb/import_process/milvus_auto_import.py`。

## 输入

Milvus 客户端、配置、维度。

## 输出

缺失则创建；已有且兼容则加载；不兼容抛出 ValueError。

## 流程

严格检查字段顺序、主键名、类型、容量、描述与双索引；旧 v2 不原地改表或删除。

## 日志

创建分支、校验成功、耗时和失败。

## 验证

旧 chunk_id 主键被拒绝；真实新 v3 集合核验。
