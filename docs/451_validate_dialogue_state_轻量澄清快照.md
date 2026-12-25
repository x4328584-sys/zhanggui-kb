# validate_dialogue_state：轻量澄清快照

输入为服务器恢复的字典，空对象初始化。输出为包含 version、revision、last_task_id、last_intent、confirmed_entities、pending 的独立副本。

pending 最多一个问题，包含原待解决问题、提取名称、已确认实体、有序候选、requested_slot、clarification_round。允许请求补充 question 或 item_names，追问最多3轮。严格检查字段与长度，总大小不超过32KiB；损坏快照明确失败，不默默回退到更早状态。

该结构不含 Flow 栈、旧答案、图片、检索结果、图节点轨迹或运行时连接。revision用于追踪修订，并非分布式CAS。Web保持单worker、同会话串行；快照随成功助手回合同次写入 MongoDB，失败不推进。

INFO只记录修订、已确认数量和是否待澄清。验证：`tests/check_intent_flow.py`、`tests/check_dialogue_persistence.py`。
