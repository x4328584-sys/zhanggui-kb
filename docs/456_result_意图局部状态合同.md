# _result：意图局部状态合同

输入为决策后的独立快照、任务ID、意图、动作、可选回答/问题/已确认实体。输出共享 WorkflowState 的局部更新，新旧问题别名同步，包含 item_names、confirmed_entities、entity_candidates、澄清状态、检索计划和私有快照。

每轮修订增加1，记录last_task_id。清空旧answer_citations/image_urls，避免旧图片随新问题返回。模型理解不决定标准主体ID，程序仅保留已查库或已由用户从服务器候选中确认的实体。

公开dialogue_summary只有 intent/action/requested_slot/clarification_round，完整快照经_history进入持久化，不下发前端。日志只记录枚举和数量。验证：`tests/check_intent_flow.py`、`tests/check_dialogue_persistence.py`。
