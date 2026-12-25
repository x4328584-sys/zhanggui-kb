# load_dialogue_state：恢复意图确认快照

位置：`kb/history.py` 的 `MongoHistoryStore.load_dialogue_state`。输入为服务器校验过的 `session_id`，输出为独立复制的快照字典，没有可恢复状态时返回 `{}`。

只查询本会话最新的成功助手消息。成功状态包括 `completed`、`needs_clarification`、`insufficient_evidence`，同时兼容没有 status 的旧助手记录。新记录按 ts、旧记录按 created_at 取各自最新项，再统一比较时间与 _id。失败消息和用户消息不会提交新的确认状态。

最新成功助手记录没有快照时直接返回 `{}`，不得跳过它恢复更早的待确认问题。存在快照时调用 `validate_dialogue_state`，损坏版本或非法字段明确失败。恢复内容只有版本、修订号、轮次、意图、已确认主体和一个待确认问题；不包含流程栈、旧答案、向量或检索结果。

INFO 记录开始、结束、耗时和是否存在快照；异常只记录类型与位置。不记录问题、主体或候选内容。验证：`tests/check_dialogue_persistence.py` 检查最新记录语义、无快照重置、损坏快照拒绝、会话隔离及深拷贝。
