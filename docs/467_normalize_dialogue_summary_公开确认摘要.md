# normalize_dialogue_summary：公开确认摘要

位置：`kb/web/dialogue_payload.py`。输入为可选摘要对象，输出仅含 intent、action、requested_slot、clarification_round 的新字典；None/空对象返回空字典。

三个文本字段必须是无控制字符且不超过 128 字符的字符串。澄清次数必须是 0–3 的整数，布尔值不作为整数接受。未知键直接剔除，因此候选、原问题、完整实体和任何历史内部字段不能经本摘要进入前端。该摘要没有流程栈或流程 ID。

纯字段转换不逐值打印；调用方沿用结果状态和耗时日志，非法类型由外层安全异常日志记录。验证：`tests/check_dialogue_persistence.py` 检查额外私有键剔除；最终载荷验证通过服务的同一容量预检。
