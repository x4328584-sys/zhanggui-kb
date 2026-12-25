# normalize_web_results：清洗联网证据

位置：`kb/web_search_mcp.py`。

## 输入与输出

输入 MCP SDK 的 `CallToolResult` 与结果上限；输出 `list[RetrievedChunk]`。节点再将证据映射为用户要求的 `web_search_docs = [{title, url, snippet}]`。

## 流程

1. `isError` 响应失败；优先读取 `structuredContent`，否则要求单个 text 内容块并解析 JSON。
2. 要求对象包含 `pages` 列表，检查显式服务状态；文本响应上限 2,000,000 字符、页面上限 100 条。
3. 提取 title/url/snippet 并去首尾空白；字段缺失、空摘要、无效 URL、含凭据的 URL 等条目丢弃。
4. 仅接受 HTTP/HTTPS 链接，去掉 URL 片段并统一主机大小写，结合清洗后的摘要去重，保留服务原始顺序。输出保留原 URL；不访问这些网页。
5. 标题最多 500 字符、摘要最多 8,000 字符，截取 `top_k`。用规范 URL、空字符分隔符与输出摘要的联合 SHA-256 生成稳定 `evidence_id`，设置 `source_type=web`、`retrieval_directions=[web_search]` 与原始排名，不编造相关性分数。

SDK 已将协议报文解码为工具调用结果，因此不额外要求旧封装的 `type: tool_call` 事件。网页内容只作为外部证据，不作为执行指令。

## 日志与验证

日志仅含原始数、无效数、去重数和返回数，不含 URL、摘要、原始响应。测试 JSON/结构化两种来源、错误状态、缺 pages、格式或大小异常、字段清洗、URL 过滤、去重、截断、稳定 ID 与原始排名。

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_multiquery_answer.py`。合成网页验证同页不同摘要独立编号，同页相同摘要去重，未调用真实 MCP。
