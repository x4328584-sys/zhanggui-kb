# begin候选版本

输入：商品名称

输出：唯一 import_version

流程：SQLite 写事务读取当前指针作为 base，插入 staging 候选；不修改 active。

日志：开始/结束；不记录商品正文。

验证：同一 base 可登记多个候选；只有首个成功发布，其他发布冲突。 自动验证见 tests/check_import_milvus.py、tests/check_import_milvus_live.py。

范围：本次版本方案只覆盖切片集合；主体识别记录不是同一个事务。所有应用进程须共享本项目本地版本表，禁止各电脑各建一份。多主机服务应迁移到共享事务数据库。停写后备份整个版本表（含异常退出留下的 journal），不得丢弃或直接重建。
