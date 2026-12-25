# node_answer_output：直接调用提交确认快照

位置：`app/query_process/agent/nodes/node_answer_output.py` 的保存助手消息阶段。沿用 state 和 QueryContext 输入，输出局部更新。

直接节点调用且未延迟存档时，将当前 dialogue_state 与助手文本、图片、引用一起传给共享 save_chat_message。存档成功之后才标记 history_assistant_saved。通过 Web runner 调用时，QueryContext.defer_answer_persistence=True，节点不提前保存，统一由服务容量预检后提交。

不修改传入状态，不增加独立状态写入，也不改变生成或引用逻辑。日志沿用节点进入、生成/前置回答分支、保存结果、耗时及安全异常记录。验证：`tests/check_dialogue_persistence.py` 检查直接节点传参；`tests/check_answer_output.py` 检查延迟存档、失败与取消行为。
