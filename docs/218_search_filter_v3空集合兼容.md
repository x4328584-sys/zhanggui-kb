# VersionRegistry.search_filter

实现位置：`kb/milvus_versions.py`。

## 输入

当前版本登记表作用域。

## 输出

上下文管理器产出过滤条件。

## 流程

没有生效版本时返回 item_name in []，避免依赖已更名的数据库 chunk_id；现有 v2/v3 都有 item_name。读锁和版本过滤不变。

## 日志

生效主体数量DEBUG，相关SDK等待日志。

## 验证

版本发布8组测试；主图PDF/MD测试。
