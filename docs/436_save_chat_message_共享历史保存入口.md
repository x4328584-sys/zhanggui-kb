# save_chat_message：共享历史保存入口

位置：`utils/mongo_history_utils.py`。输入：session_id、role、text、rewritten_query、item_names，必需关键字 query_id；可选 store、image_urls、citations、status。输出 MongoDB 消息标识。

助手消息委托 `store.save_answer` 一次幂等更新正文、图片、引用；用户/系统消息委托既有 `save_message`。同 session_id/query_id/role 唯一键避免重试产生重复文档。非助手消息不接受图片和引用。

未传 store 时临时创建 MongoHistoryStore，并在成功、失败和取消的 finally 中关闭；注入的共享实例由拥有者关闭。未配置数据库抛 HistoryUnavailable，不把未存档标记为成功。

日志覆盖开始/完成/耗时、角色、图片与引用数量；异常只记录类型和代码位置，不记录正文/凭据/URL。验证：`tests/check_answer_transport.py` 的幂等、关闭和取消场景。
