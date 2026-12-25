> 2026-10-10 更新：当前 v3 使用 `pk` 作为数据库主键，`chunk_id` 保持源字符串编号。下文为此前实现记录；当前参数、字段及验证见 [v3 变更验收](223_v3业务列结构与状态变更验收.md) 和 docs/209—222。

# insert_auto_chunks：版本批插入与自增ID回填

输入：客户端、全量准备结果（必须含 import_version，所有 records.metadata.import_version 必须一致）、配置；返回已回填chunk_id的切片副本。

按 MILVUS_CHUNK_BATCH_SIZE 串行insert，不提交AutoID主键；逐批校验数量、主键范围和唯一性，兼容protobuf整数回执容器。保留source_chunk_id，新增import_version。全批成功后仅按商品+本次版本强一致回读，核对ID到源片/任务映射。

任一批失败停止，不自动重发可能已落库的批次；物理候选可能部分存在，但没有发布指针所以不可检索。外层重试新建版本，不先删除旧版。旧版本和失败候选等待延迟回收。

INFO记录批次、数量、耗时；等待有进度，ERROR仅类型位置。验证：第二批失败旧版仍可查，重复导入不混入旧版ID，真实35片回读与混合检索。
