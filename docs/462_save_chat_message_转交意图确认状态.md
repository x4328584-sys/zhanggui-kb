# save_chat_message：转交意图确认状态

位置：`utils/mongo_history_utils.py`。输入为消息参数、显式 query_id，以及可选 `dialogue_state`；输出消息 ID。

助手消息将快照与文本、图片和引用一起转交 `MongoHistoryStore.save_answer`。用户和系统消息不允许携带快照，避免将尚未完成的一轮当作已经确认的状态。直接调用未提供 store 时创建临时客户端，并在成功、失败或取消时关闭自有客户端；注入的客户端生命周期仍由调用者管理。

INFO 记录角色、图片数、引用数和耗时；异常仅类型与位置。验证：`tests/check_dialogue_persistence.py` 的原子写入和直接节点路径，以及 `tests/check_answer_transport.py` 的客户端生命周期检查。
