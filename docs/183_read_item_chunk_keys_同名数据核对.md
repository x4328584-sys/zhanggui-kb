> 2026-10-10 更新：当前 v3 使用 `pk` 作为数据库主键，`chunk_id` 保持源字符串编号。下文为此前实现记录；当前参数、字段及验证见 [v3 变更验收](223_v3业务列结构与状态变更验收.md) 和 docs/209—222。

# read_item_chunk_keys：版本内映射核对

代码：kb/import_process/milvus_auto_import.py。输入客户端、item_name、配置以及可选 version；输出 chunk_id 到 (source_chunk_id, task_id) 映射。

指定 version 时商品条件与 metadata.import_version 同时匹配；生产插入校验必须指定当前候选。未指定仅供诊断全部物理记录，不能用于应用检索。Strong 分页至结束，finally关闭迭代器，验证INT64范围与唯一性，不读正文向量。

INFO记录进度数量和耗时，ERROR仅类型位置。验证：版本隔离、旧版共存、JSON筛选真实执行、ID映射一致。
