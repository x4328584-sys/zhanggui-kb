# node_item_name_confirm：意图确认与改写

实现位于 `kb/query_process/node_item_name_confirm.py`，兼容入口为 `app/query_process/agent/nodes/node_item_name_confirm.py`。共享状态是WorkflowState，Runtime提供history_store。

输入要求有效原问题和task_id，可带chat_history/dialogue_state。live模式调用轻量意图主流程；stub模式明确跳过模型及Milvus，保留原流程测试语义。输出同步 rewritten_query/rewritten_question、item_names/confirmed_entities，并追加本节点轨迹，随后更新本轮用户历史元数据。

问候、帮助、澄清等前置回答由原条件路由直达答案节点；明确问答进入原多路检索。节点未私建第二个LangGraph，未替换RRF、Rerank、答案生成实现。关键日志包含模式、历史条数、意图终态、候选数量、同步结果和耗时。

验证：`tests/check_intent_flow.py` 的真实节点与主图mock联调；`tests/check_query_registration.py` 和 `tests/check_query_graph.py` 保留骨架路径验证。

## 明确禁网优先于参数组

`manual_scope` 从用户原问或恢复选择时的待确认问题识别明确禁网、仅限本地等范围。所有线上参数组均从局部返回的新检索计划移除网页方向。子题只能继续缩小方向，不能重开网页。普通提到手册或设备联网故障仍沿用各参数组的偏好。服务端禁用网页始终优先。日志只记录限制原因与剩余方向数。

执行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_web_search_mcp.py`。使用模拟传输和 MCP 会话，遍历全部参数组，检查禁网原问和改写子题均不创建搜索客户端、不调用工具。明确允许和服务端禁止分别作为正反对照。本检查只覆盖网页检索，未请求真实服务。
