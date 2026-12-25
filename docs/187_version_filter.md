# version_filter

输入：商品名、32 位版本号、legacy 标记

输出：Milvus 精确筛选表达式

流程：复用商品字符串转义；新版本按 metadata.import_version，历史数据按该键不存在；始终同时限定商品。

日志：无正文日志；由调用方记录阶段。

验证：复杂引号/反斜杠名称、非法版本号、服务端 JSON exists 语法。 自动验证见 tests/check_import_milvus.py、tests/check_import_milvus_live.py。

范围：本次版本方案只覆盖切片集合；主体识别记录不是同一个事务。所有应用进程须共享本项目本地版本表，禁止各电脑各建一份。多主机服务应迁移到共享事务数据库。停写后备份整个版本表（含异常退出留下的 journal），不得丢弃或直接重建。
