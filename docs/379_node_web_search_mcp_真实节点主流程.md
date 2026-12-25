# node_web_search_mcp：真实联网节点主流程

主实现：`app/query_process/agent/nodes/node_web_search_mcp.py`；`kb/query_process/node_web_search_mcp.py` 保留兼容导出。节点返回局部更新，不原地修改 `WorkflowState`。

## 输入与输出

只接受 `rewritten_query` 作为搜索词，另读取 `retrieval_plan.enabled_directions` 和 `query_execution_mode`。

有有效搜索词时返回以下局部字段。

- `web_search_docs`：`[{title, url, snippet}]`，供业务按用户指定格式读取。
- `web_chunks`：统一证据格式，供现有重排/回答合同使用。
- `retrieval_results.web_search`：本方向问题、证据、状态、耗时以及可选的固定错误码。
- `query_node_trace`：当前节点名。

三个结果列表分别创建或深复制，避免下游修改相互污染。没有写入 MongoDB、Milvus 或修改其他召回方向。

## 流程与分支

1. 提取 `rewritten_query`，缺失或为空立即返回 `{}`，不读配置、不联网；非法类型直接抛出输入错误。
2. 禁用联网方向或显式 stub 模式时返回空结果与 skipped 诊断（`DIRECTION_DISABLED` / `STUB_NOT_IMPLEMENTED`），保持全图离线验证可用。
3. 缺密钥时返回 `skipped / MISSING_CONFIG`。配置异常与搜索异常分别返回 `failed / CONFIG_FAILED` 和 `failed / SEARCH_FAILED`，协程取消仍向上传播。
4. 正常返回使用 `complete`，包括零命中。重试没有可用网页时，显式返回空的 `web_search_docs`、`web_chunks` 和本方向的 `chunks`，按[方向合并规则](257_merge_retrieval_results方向合并规则.md)覆盖旧命中。其他方向不回写。本轮没有合法搜索词时不构造无效分支，调用方仍须为新问题初始化状态。

## 日志与验证

记录节点开始、跳过分支、搜索阶段、数量、输出字段和耗时；失败只记录阶段、异常类型和代码位置。离线验证缺字段不联网、stub/禁用、真实成功/空/失败、局部更新、输入不变、列表隔离、取消传播和日志脱敏。主图测试同时核对原有八节点注册和汇合顺序。

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_web_search_mcp.py`，用 MCP 替身先建立命中再重试，核对状态合并和重排输入，未连接真实 MCP。
