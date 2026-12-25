# delete_item_chunks：已停用

原函数先删除同 item_name 的所有数据，无法保证失败恢复，现已从代码移除，避免误用。替代逻辑是 VersionRegistry.cleanup：仅清理超过保留期的退役/失败版本，绝不按商品全量删除当前生效数据。

输入、输出、流程、日志和验证见 docs/194_cleanup延迟回收.md。旧版本说明仅保留在历史验收记录中。
