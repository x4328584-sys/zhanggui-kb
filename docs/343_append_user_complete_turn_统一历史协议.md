# append_user / complete_turn

实现：`kb/history.py`；旧 `kb/web/query_history.py` 仅重新导出同一个类。

append_user 输入 session_id/query_id/content，输出 None。兼容参数仍名为 content，但真实存储字段为 text。它完整校验并复用 `_save_message(insert_only=True)`，重复接收同轮任务不会重置已经由节点保存的正文、ts、改写或主体。

complete_turn 输入 session_id/query_id/metadata/result，输出 None。metadata 含 rewritten_query/item_names；result 是服务端已完成类型、状态、容量校验后的真正对外结果。它先验证全部字段，再读出当前轮原始用户文本并调用 update_user_context，最后用共同写入 helper 原子 upsert 助手的六字段及 citations/images/status。仅 completed/needs_clarification 且非空答案写助手；stub 和 failed 不保存占位提示或伪成功答案。没有用户记录时明确失败，不能凭空编造原始问题。

Web 与节点必须使用同一个 query_id，使接收、节点回填、完成归档落在同一条 user 记录。多文档写入不是 Mongo 事务，不宣称原子回滚；Web 的终态预检、提交期延迟取消规则见 308/310。

日志仅含会话、轮次、状态和数量；验证重试、用户上下文保留、成功助手写入、stub/failed 过滤及关闭期间最终状态一致性，见 `tests/check_history_tools.py` 与 `tests/check_query_history.py`。
