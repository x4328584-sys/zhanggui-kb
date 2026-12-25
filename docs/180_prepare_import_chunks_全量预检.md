> 2026-10-10 更新：当前 v3 使用 `pk` 作为数据库主键，`chunk_id` 保持源字符串编号。下文为此前实现记录；当前参数、字段及验证见 [v3 变更验收](223_v3业务列结构与状态变更验收.md) 和 docs/209—222。

# prepare_import_chunks：全量预检

代码：kb/import_process/milvus_auto_import.py。输入共享状态与配置，输出切片副本、预处理记录、提取的向量维度和商品名。没有网络调用。

验证非空 chunks、task_id、item_name、唯一 source_chunk_id、关联字段、所有切片的 Dense/Sparse 完整性、有限值、统一维度、文本字节容量和 JSON 可序列化。复用既有 BGE 向量校验，当前模型要求 1024 维。明确标记 partial/failed 的向量结果拒绝入库。

首次使用原字符串 chunk_id 作为 source_chunk_id；已入库的整数 chunk_id 必须同时带原 source_chunk_id，支持重新提交完整结果。所有改动均在深复制上进行。可从任务/路径派生缺失文档标识，但不能混入不同主体、任务或文档关联的切片。

输出记录不包含 AutoID 主键。先校验整份输入，再进行环境和清理步骤，避免后段非法切片导致先删后失败。INFO 记录数量/维度和耗时，异常只记录类型/位置。离线测试验证最后一片非法也不会触发任何数据库请求。
