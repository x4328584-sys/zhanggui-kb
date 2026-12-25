# QueryContext：答案运行依赖

位置：`kb/query_process/context.py`。输入是同轮历史存储、可选异步 `emit(event, data)` 回调和 `defer_answer_persistence`（默认 False）。输出不可变运行上下文；这些依赖不进入 WorkflowState、日志或模型提示词。

Web runner 注入 `defer_answer_persistence=True`，节点只返回答案，MongoDB 保存延迟到服务完成最终事件容量预检之后。独立节点使用默认 False 时自行完成历史保存。流式标记通过状态副本 `is_stream` 传递。

日志由使用此上下文的节点/runner 记录，不打印上下文对象。验证：`tests/check_answer_transport.py` 的上下文注入及输入不变场景。
