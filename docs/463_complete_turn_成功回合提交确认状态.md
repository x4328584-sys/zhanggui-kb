# complete_turn：成功回合提交确认状态

位置：`kb/history.py`。输入为会话、query_id、私有 `_history` 元数据与经过服务容量预检的最终结果；无额外返回值。

先校验全部参数和成功结果的快照，再读取本轮用户记录并更新其改写问题、商品名，保留原始问题和首次时间戳。仅 completed/needs_clarification 且答案非空时保存助手消息和快照。若节点已确认保存助手记录，则保留现有重复保护。stub、失败和空答案不会提交新的确认状态。

服务仍先预检最终 HTTP/SSE 载荷容量，再调用本函数，写入成功后才发布唯一 final。取消若发生在提交区间，将等待提交完成，避免已保存成功答案却交付失败终态。正文生成失败或容量不足时，下一轮仍从上次成功快照继续。

INFO 记录回合状态和生命周期；不记录快照正文。验证：`tests/check_dialogue_persistence.py` 检查失败/容量不足不提交，`tests/check_answer_transport.py` 检查容量、取消、单 final 与重复保护。
