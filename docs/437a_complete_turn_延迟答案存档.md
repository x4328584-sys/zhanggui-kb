# complete_turn：延迟答案存档

位置：`kb/history.py`。输入同轮 metadata 和最终可发布 result；输出 None。仍要求本轮用户记录存在，并先更新用户改写问题与主体，保持原始文本。

完成/追问且有真实答案时调用共享 `save_chat_message`。若 `history_assistant_saved=True`，只更新用户上下文，避免重复保存已由直接节点完成的助手消息。stub/failed/空答案不产生助手记录。image_urls 优先，兼容 images；引用/图片类型在写入前校验。

日志记录会话、轮次、状态及工具生命周期，不记录正文。验证：历史工具原有回归与 `tests/check_answer_transport.py`，覆盖重复保存保护、用户原问题不覆盖、容量失败无助手存档。
