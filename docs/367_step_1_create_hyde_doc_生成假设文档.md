# step_1_create_hyde_doc：生成假设文档

位置：`app/query_process/agent/nodes/node_search_embedding_hyde.py`。

## 输入与输出

输入 `query: str`、`item_names: list[str]`、`config: HyDEConfig`。输出去除首尾空白的假设正文字符串。空问题、非法商品范围、缺失模型配置、异常响应均抛出异常；不以问题或商品名替代失败结果。

## 流程

1. 独立调用同样使用 `extract_search_context` 校验问题及商品名，并保留商品名称原样。
2. 使用固定系统提示词，用户消息通过 JSON 承载问题和商品名。请求共享兼容接口的 `/chat/completions`，设置模型、温度、`max_tokens` 和 `stream=False`。
3. 模型名称以 `qwen` 开头时附加 `enable_thinking=False`，其他模型不传此扩展字段。实际接口是否支持仍由调用结果决定。
4. 在 `requests.Session()` 上下文中复用 `post_service_json`。禁止重定向，仅网络错误、429、5xx 可按配置重试；本阶段不另套格式重问循环。
5. 响应必须恰有一条 choice；`finish_reason` 必须为 `stop`，message 必须为 assistant 对象，不能含有效的 tool_calls 或 refusal。
6. `content` 必须为非空字符串，去除首尾空白后不超过字符上限，不能含 `<think>` 或 `</think>`；只读取可见 content，不读取 reasoning_content。

`length`、工具调用、内容过滤等其他结束状态均拒绝，不截取部分生成结果冒充完整文档。接口设置 token 上限，返回后另外执行字符限制，编码时仍须通过 BGE tokenizer 校验。

## 日志

`@log_step` 记录开始、完成、耗时和失败位置。INFO 记录问题字符数、商品数量、token 上限及输出字符数；长等待每 15 秒报告阶段和耗时。HTTP 重试仅记录固定 label、状态、次数和等待时间，不输出请求、响应、密钥或 URL。

## 验证

`tests/check_search_embedding_hyde.py` 模拟 HTTP，检查消息结构、模型参数、Qwen 扩展字段、只请求一次生成链及异常分支：空/多条 choices、错误 role、空正文、超长、截断、拒绝、tool_calls、思考标签。敏感占位文本不得进入日志。

真实调用使用 `tests/check_search_embedding_hyde_live.py`，需要可用模型配置，会发起短文本生成；遇到可重试错误时可按配置再次请求。脚本结果应单独记录。本文描述实现及验证方法，不表示真实服务已经验证通过。
