> 2026-10-10 更新：当前 v3 使用 `pk` 作为数据库主键，`chunk_id` 保持源字符串编号。下文为此前实现记录；当前参数、字段及验证见 [v3 变更验收](223_v3业务列结构与状态变更验收.md) 和 docs/209—222。

# auto_chunk_schema：自增主键集合

代码：kb/import_process/milvus_auto_import.py。输入配置与提取的维度，输出 SDK Schema 和索引，不访问网络。

主键 chunk_id 为 INT64、auto_id=True。source_chunk_id 保存原字符串编号，其他字段包括 document_id、item_id、item_name、task_id、正文、标题、来源、JSON 元数据和双向量。索引为 Dense AUTOINDEX/IP、Sparse SPARSE_INVERTED_INDEX/IP。模型和文本配方指纹保留于描述中。

当前集合默认名 zhanggui_chunks_bge_m3_auto_v2；旧集合为手动主键，不能直接切换主键类型，因此保留旧集合并使用新名称。模型维度不兼容立即报错，不自动改表或丢弃数据。

本函数不输出业务数据；调用者记录准备阶段。验证主键类型、AutoID、字段完整性、维度与模型指纹。

参考：[Milvus Primary Field & AutoID](https://milvus.io/docs/primary-field.md)。AutoID 不应假设为从 1 开始或连续的序号，以插入回执为准。
