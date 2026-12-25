# auto_chunk_schema

实现位置：`kb/import_process/milvus_auto_import.py`。

## 输入

模型配置与 dimension=1024。

## 输出

Schema、Dense/Sparse IP 索引。

## 流程

前四列固定 pk(INT64 AutoID)、file_title、item_name、content；其他关联字段、metadata、dense、sparse 放后面。Schema 指纹升级为 v3。此改动保证默认业务列顺序，并不从数据库删除检索需要的向量列。

## 日志

开始、四列名称、向量维度、耗时、失败。

## 验证

检查完整字段顺序、pk 主键及 AutoID、索引；真实 describe_collection 回读。
