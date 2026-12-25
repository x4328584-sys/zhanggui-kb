# VersionRegistry初始化与transaction

输入：环境配置、本地路径、事务模式

输出：SQLite 注册表及安全关闭的事务上下文

流程：路径相对项目根目录；作用域为服务地址/数据库/集合哈希。创建 scopes、versions、active 表。DELETE journal + synchronous FULL；失败回滚，关闭连接。写事务 IMMEDIATE；清理 EXCLUSIVE；读事务持续到检索结束。

日志：等待 15 秒输出状态；异常类型和代码位置，不含 SQL 参数。

验证：SQLite 文件可重开；事务异常不提交；禁止 WAL；同文件跨连接 CAS。 自动验证见 tests/check_import_milvus.py、tests/check_import_milvus_live.py。

范围：本次版本方案只覆盖切片集合；主体识别记录不是同一个事务。所有应用进程须共享本项目本地版本表，禁止各电脑各建一份。多主机服务应迁移到共享事务数据库。停写后备份整个版本表（含异常退出留下的 journal），不得丢弃或直接重建。
