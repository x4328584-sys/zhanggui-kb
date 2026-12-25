> 2026-10-10 更新：当前 v3 使用 `pk` 作为数据库主键，`chunk_id` 保持源字符串编号。下文为此前实现记录；当前参数、字段及验证见 [v3 变更验收](223_v3业务列结构与状态变更验收.md) 和 docs/209—222。

# hybrid_search版本过滤接入

输入：原两路 AnnSearchRequest、集合、可选 version_settings

输出：仅生效版本的融合结果；服务失败 None

流程：配置切片集合自动 bootstrap 后用 search_filter 包裹 RPC，重新创建两路请求保留 expr_params 和原条件、强制 Strong。主体集合保持现有逻辑。调用原生 SDK 或 Attu 不经过此层，会看到全部物理版本；应用检索必须使用该封装。

日志：现有分级日志及版本数量，不输出向量/正文/查询参数。

验证：Dense/Sparse 两路均有限定，调用方请求不变；注册表出错不得退回无过滤查询。 自动验证见 tests/check_import_milvus.py、tests/check_import_milvus_live.py。

范围：本次版本方案只覆盖切片集合；主体识别记录不是同一个事务。所有应用进程须共享本项目本地版本表，禁止各电脑各建一份。多主机服务应迁移到共享事务数据库。停写后备份整个版本表（含异常退出留下的 journal），不得丢弃或直接重建。
