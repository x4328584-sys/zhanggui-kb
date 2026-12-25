# persist_confirmation_history：确认消息保存

位置：`kb/query_process/node_item_name_confirm.py`。

输入：WorkflowState、节点局部updates、可选HistoryWriter。需要原问题original_question、session_id、task_id。改写来自updates.rewritten_question，确认主体来自confirmed_entities[].name，转换为rewritten_query/item_names保存。原问题独立保留为text，不被改写覆盖。

输出：保存成功True，未注入/未配置存储False；状态或存储失败抛异常。不会原地修改传入state/updates。节点将结果以history_user_saved局部更新合并到共享状态，仅表示用户消息保存情况。

流程：检查依赖 → 校验会话与轮次 → 提取主体并去重 → await update_user_context按同一session/task/user键保存 → 记录完成。Web已append的用户消息被补充元数据，同轮重试不新增记录、不重置原时间。显式注入的独立节点也可首次upsert。

日志：开始、跳过分支、会话/任务ID、保存用户消息数1、主体数、耗时；失败类型及代码位置。不记录问题、改写文本、主体名称、URI或原始异常详情。失败转换为HistoryUnavailable，使Web返回安全的历史不可用状态。

验证：tests/check_node_confirmation_history.py覆盖输入不变、元数据字段映射、缺失标识、数据库异常、Runtime并发隔离；真实数据库检查使用独立随机会话。
