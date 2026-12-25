# load_web_search_config：读取联网配置

位置：`kb/web_search_mcp.py`。

## 输入与输出

无显式参数；读取项目根目录 `.env` 和进程环境，返回 `WebSearchConfig`。`load_dotenv(..., override=False)` 保留已经设置的进程变量。

| 环境变量 | 用途 / 默认值 |
| --- | --- |
| `DASHSCOPE_API_KEY` | 联网服务密钥；不复用 `OPENAI_API_KEY` |
| `WEB_SEARCH_MCP_URL` | EnhancedSearch Streamable HTTP 地址 |
| `WEB_SEARCH_MCP_TOOL` | `search_pro` |
| `WEB_SEARCH_TIMEOUT` | 30 秒，覆盖连接、搜索、重试及退避 |
| `WEB_SEARCH_MAX_ATTEMPTS` | 2 次 |
| `WEB_SEARCH_TOP_K` | 5 条 |

## 流程

读取变量、应用默认值、转换数值类型，最后由配置类校验。转换或校验失败向调用者抛出；节点只记录安全异常分类并返回空更新。调用此函数不会建立网络连接。

## 日志与验证

`log_step` 记录开始、结束、耗时或安全异常位置；不打印环境变量值、密钥、请求头。使用隔离环境和替身 dotenv 测试默认值、覆盖顺序、非法数值和缺密钥。真实配置只留在后端，不写入前端 HTML 或版本管理示例。
