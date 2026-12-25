# update_user_context

实现：`kb/history.py`。

输入：`session_id, query_id, *, text, rewritten_query, item_names`。query_id 必须显式提供非空字符串，不能生成新的轮次 ID；item_names 必须为字符串列表。

输出：None；保存或更新当前轮的唯一 user 文档。

流程：完整校验后复用 `_save_message`。session_id/query_id/role 为匹配条件；原始 text 与 ts 只在首次创建时写入，rewritten_query/item_names 通过 `$set` 回填。此前没有 Web append_user 的独立节点调用也能 upsert；已有消息重试时不改变原始问题或时间，不插入第二条用户消息。

日志：INFO 记录开始、结束、任务标识、主体数量；ERROR 仅类型与位置。

验证：`tests/check_history_tools.py` 覆盖独立 upsert、Web 与节点共用 query_id、重复回填不覆盖原 text/ts、仅更改改写问题和主体列表。
