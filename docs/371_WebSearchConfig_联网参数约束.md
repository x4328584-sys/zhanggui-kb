# WebSearchConfig：联网参数约束

位置：`kb/web_search_mcp.py`。

## 输入与输出

输入搜索专用 `api_key`、MCP `url`、`tool_name`、总等待时间 `timeout`、最大尝试次数 `max_attempts`、结果上限 `top_k`；输出不可变配置对象。密钥不参与对象的 `repr`。

默认地址为 `https://dashscope.aliyuncs.com/api/v1/mcps/EnhancedSearch/mcp`，工具为 `search_pro`，总时限 30 秒、最多 2 次尝试、最多 5 条结果。

## 流程

构造时校验 HTTPS `/mcp` 地址，不允许 URL 内含用户名、密码、查询参数或片段；密钥不能含空白。超时限定 1–60 秒，尝试次数限定 1–3，结果数限定 1–10。配置允许空密钥，由节点识别后跳过外部调用；工具名必须非空。

这是当前接入地址的配置，不将 OpenAI 兼容模型接口地址用作 MCP 地址。

## 日志与验证

配置对象不单独记录密钥或连接参数；加载函数与节点负责阶段日志。离线测试应覆盖默认值、非法协议/凭据/参数、边界及超界值、密钥 `repr` 脱敏。不要把配置对象或真实环境文件写入测试报告。
