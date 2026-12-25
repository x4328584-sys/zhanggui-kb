# MongoHistoryStore.save_answer：答案归档

输入：会话、轮次、文本、改写问题、主体列表、图片列表、引用列表和结果状态。输出消息标识。位置：`kb/history.py`。

沿用消息字段校验，助手状态允许 completed/needs_clarification/insufficient_evidence；图片通过统一边界清洗，引用必须是对象列表。使用 `_save_message` 原子 upsert，保存 image_urls，同时保留 images 旧字段；首次 ts 不随重试改变。公开历史记录及 LangChain 消息元数据同时返回 image_urls/images。

日志记录保存生命周期、图片数和引用数，不记录内容。验证：`tests/check_answer_transport.py` 与 `tests/check_history_tools.py`，检查同轮仅一条助手记录、首次时间戳稳定、图片引用可恢复及输入深拷贝。
