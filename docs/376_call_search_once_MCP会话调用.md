# _call_search_once：MCP 会话内搜索

位置：`kb/web_search_mcp.py`。

## 输入与输出

输入标准化问题与 `WebSearchConfig`；异步返回 SDK `CallToolResult`。失败保留异常交给上层重试/节点处理，不自行修改共享状态。

## 流程

1. 使用 httpx 异步客户端添加 Bearer 鉴权，禁用自动重定向。
2. 通过官方 `mcp.client.streamable_http.streamable_http_client` 打开当前 `/mcp` 连接，再建立 `ClientSession` 并 initialize。
3. `list_tools()` 中找到唯一的配置工具名；使用其 JSON Schema 校验固定参数 `{"query": query}`。拒绝含 `$ref` 的 schema，避免校验时获取额外远程引用。
4. `await session.call_tool(config.tool_name, {"query": query})` 获取实际搜索结果。
5. 会话、传输和 HTTP 客户端依次退出异步上下文，成功、异常、取消均进入清理流程。

当前实际服务是 EnhancedSearch Streamable HTTP，工具名 `search_pro`。不直接套用旧教程的 `MCPServerSse`、`bailian_web_search` 和旧事件封装；服务端 schema 才是实际参数依据。

## 日志与验证

记录连接/初始化、调用阶段和问题字符数，不输出密钥、头、地址、问题或响应。替身客户端验证初始化、枚举、schema 校验和调用顺序，以及成功/失败/取消三条路径的上下文退出；真实调用单独记录验收结果。
