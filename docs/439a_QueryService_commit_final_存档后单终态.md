# QueryService._commit_final：存档后单终态

输入已通过容量预检的 payload 与用户上下文，输出 None。已配置持久历史时调用 complete_turn，其真实 MongoDB 实现复用 save_chat_message。成功保存非空实际答案后才将 history_assistant_saved 置 True，然后调用 `_finish` 发布唯一 final。

沿用 shield 提交区间：取消等待数据库提交与发布结束；数据库失败不发布成功。日志记录安全异常位置及延迟取消状态，不记录正文。验证：`tests/check_answer_transport.py` 的存档闸门/取消测试及历史回归，证明存档前无 final、取消后数据库与最终信号一致。
