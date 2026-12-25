# persist_confirmation_history：意图历史同步

输入为原状态、意图节点更新及可选历史存储。输出bool指示本轮用户记录元数据是否成功同步。

使用session_id/task_id唯一轮次更新用户原始问题，优先读取 rewritten_query 和 item_names，兼容旧字段。保留原问题，不新增重复用户消息。未注入存储时返回False；存储异常统一报HistoryUnavailable，日志仅类型和位置。

此步骤同步用户元数据，不提交对话快照。快照在下游答案成功时与助手正文同次upsert，避免检索/生成失败后误推进待确认上下文。INFO记录会话、轮次、主体数量和结果，不记录正文。

验证：`tests/check_query_history.py`、`tests/check_intent_flow.py`、`tests/check_dialogue_persistence.py`。
