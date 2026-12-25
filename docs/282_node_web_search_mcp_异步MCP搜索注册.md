# node_web_search_mcp：异步MCP搜索注册

主实现：`app/query_process/agent/nodes/node_web_search_mcp.py`；`kb/query_process/node_web_search_mcp.py` 保留兼容导出，注册入口不变。

输入：严格读取 `rewritten_query`、可选检索计划和执行模式；缺失或空问题直接返回 `{}`，不回退原问题。

输出：真实成功时返回 `web_search_docs`（title/url/snippet）、统一证据 `web_chunks`、`retrieval_results.web_search` 及节点轨迹；真实空结果或异常返回 `{}`。显式 stub 或禁用时保留 skipped 空结果与诊断。

流程：采用 async def，通过 EnhancedSearch Streamable HTTP MCP 连接并调用 `search_pro`，校验工具 schema、清洗 pages、构造证据；总超时、临时错误重试和异步上下文清理见 `docs/378_search_web_mcp_总时限与重试.md`。整图仍使用 `ainvoke/astream`，另提供普通脚本用同步包装，禁止嵌套事件循环。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py` 检查注册；`tests/check_query_graph.py` 检查主图屏障。联网节点业务和真实服务验收独立进行，方法见 `docs/382_联网搜索配置与验证入口.md`。Web 默认 stub，不以注册或主图离线通过宣称真实联网成功。

