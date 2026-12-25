# understand_turn：异步意图理解

实现：`app/query_process/dialogue/understanding.py`。

## 输入与输出

`await understand_turn(query, history, dialogue_state)` 返回严格六字段理解结果。不保存历史、不连接 Milvus、不直接变更工作流状态。

## 流程

1. 构造轻量消息并读取意图专用模型设置。
2. 在覆盖整个操作的总超时内，以非流式调用可靠 `generate_answer` 传输工具。
3. 严格解析单个 JSON 对象，拒绝重复字段、代码围栏和额外结构；复用 `validate_understanding`。
4. JSON/结构错误只允许一次纠正重试；使用固定提醒，不把错误响应复述进 prompt。连续无效时抛安全 `ValueError`。
5. 模型传输错误向上传播，不伪造理解结果；超时抛受控错误；取消继续传播并由底层释放连接。

格式最多 2 次，每次传输对暂时错误最多 2 次；整个操作仍受默认 30 秒总时限约束，不是每次格式重试重新获得一个完整时间预算。

## 日志与验证

记录阶段、格式尝试次数、完成耗时和固定类型；底层等待每 15 秒提示，不输出正文/响应/密钥。`tests/check_intent_tools.py` mock 验证一次格式修复、重复键拒绝、重试耗尽、总超时、取消清理、非流式调用及敏感内容不进日志。未在本脚本运行真实 API。
