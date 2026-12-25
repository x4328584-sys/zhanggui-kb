# node_item_name_confirm：意图确认节点注册

> 本文保留早期骨架登记说明。当前live意图确认、改写、主体对齐和澄清已完成，见[最新节点说明](458_node_item_name_confirm_意图节点.md)；下文占位行为仅适用于显式stub测试。

位置：kb/query_process/node_item_name_confirm.py。

输入：original_question、session_id、task_id 与可选 chat_history。Web 运行时通过 `Runtime[QueryContext]` 注入本轮共用的历史工具，不将数据库客户端放入状态。

输出：rewritten_question 原样透传、intent_status=pending，以及空的主体候选、确认主体和澄清字段；新增 `history_user_saved` 表示本轮用户消息是否已同步。节点只返回局部更新，不修改输入。

流程：主体提取、问题改写、向量对齐仍是占位；MongoDB 同步已实现。节点调用 `persist_confirmation_history`，按 session_id + task_id + user 更新同一条用户记录的 rewritten_query/item_names，保留原始 text 和首次 ts。当前尚无识别结果，因此改写透传原问题、主体列表为空。未注入历史工具的离线图明确跳过保存；已配置的存储失败则终止并返回安全错误。

详细说明见 [历史保存](348_persist_confirmation_history_确认消息保存.md) 和 [Web调用链](349_kb002_Web与确认节点调用链.md)。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py` 检查登记与独立调用；`tests/check_node_confirmation_history.py` 验证运行依赖注入、同轮回填、状态不变、并发隔离及保存失败。独立节点现为 async，必须 await。真实服务器验收使用 `tests/check_query_history_remote.py`，仅删除测试自己创建的随机会话。

