# _read_answer_once：单次异步答案请求

实现：`app/lm/answer_utils.py`；辅助函数 `_decode_json` 和 `_answer_text` 负责结构及正文校验，内部 `consume_event` 负责解析一个完整 SSE 事件。

## 输入与输出

输入消息列表、`AnswerConfig`、流式开关和增量缓冲器；返回完整原始正文字符串。函数不做重试，不写历史，不发送 final。

## 流程

`model_tls` 按 SSL_CERT_FILE 和 SSL_CERT_DIR 的值复用进程内的证书校验上下文。冷启动在后台线程初始化，锁只保护构造过程。各次调用仍独立创建并关闭客户端，不共享授权头、Cookie 或流。更换相同路径下的证书文件后需重启服务。日志和等待进度由外层模型调用统一记录。离线验证见 `tests/check_phase26.py` 和 `kb/eval/phase26/loop_probe.py`。

通过已安装的 httpx 创建异步客户端，请求 API 根地址下的 `/chat/completions`。请求固定单个候选，不启用工具；Qwen 模型增加 `enable_thinking=False`。禁止重定向，避免鉴权头随跳转发送到其他地址。

非流式请求限制响应大小，解析唯一 `choices[0].message.content`；必须是 assistant 消息、`finish_reason="stop"`、非空字符串正文，不接受截断、拒绝或工具调用作为完成答案。

流式请求要求 `text/event-stream`，按 SSE 空行组装事件，支持多行 data、注释和标准元信息。只累计 `delta.content`，不向前端发送 reasoning_content、tool_calls 或 function_call；usage 空 choices 事件可跳过。候选序号必须为 0，finish_reason 只能为空或 stop；DONE 之前必须已经收到 stop。正常关闭且已收到 stop 的流也可完成。

正文长度超过 max_chars、包含思考标签、非法 JSON/结构、stop 后追加正文，均失败。收到完整 stop 后校验正文，再 flush 剩余增量。返回值保留原始空白，以保证所有 delta 拼接后与最终答案一致。

`async with` 覆盖客户端和响应，成功、异常、超时和取消时均关闭。单次请求无隐式重试；上层统一决定是否可重试。

## 日志与验证

本函数不输出响应、正文、请求体、鉴权头或 URL；上层记录阶段和安全异常。MockTransport 已验证流式/非流式解析、思考字段过滤、空正文、缺 stop、length 截断及响应释放。

协议依据：[百炼流式输出](https://help.aliyun.com/en/model-studio/stream) 与 [百炼兼容 Chat API](https://help.aliyun.com/en/model-studio/qwen-api-via-openai-chat-completions)。
