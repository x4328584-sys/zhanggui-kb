# snapshot_document_chunks：文档旧片快照

> 历史版本记录：当前核心节点已按最新要求改为同 item_name 先删后插、AutoID 回填、失败抛 ValueError。当前实现与验收见文档 176、180～186；原文描述不再代表当前流程。

代码：`kb/import_process/node_import_milvus.py`。输入 SDK 客户端、非空文档 ID、配置；输出本文件的数据库主键到 task_id 的映射，不含正文或向量。

通过既有字符串转义函数构造 document_id 等值条件，使用 Strong 一致性 query_iterator，每批 512 条读取到结束，不以固定单页上限代替全部数据。检查响应字段及重复主键；任何错误均抛出，不返回不完整快照，finally 关闭迭代器。

INFO 记录开始、分页数量和耗时；远程等待定期提示，异常仅类型和代码位置。快照供后续差集清理，限定可删除的旧记录集合。

验证包括多页、迭代器关闭、异常不返回部分结果和真实文件读取。官方接口：[query_iterator](https://milvus.io/api-reference/pymilvus/v2.6.x/MilvusClient/Vector/query_iterator.md)。
