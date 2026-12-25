# node_item_name_confirm：意图确认与改写

实现位于 `kb/query_process/node_item_name_confirm.py`，兼容入口为 `app/query_process/agent/nodes/node_item_name_confirm.py`。共享状态是WorkflowState，Runtime提供history_store。

输入要求有效原问题和task_id，可带chat_history/dialogue_state。live模式调用轻量意图主流程；stub模式明确跳过模型及Milvus，保留原流程测试语义。输出同步 rewritten_query/rewritten_question、item_names/confirmed_entities，并追加本节点轨迹，随后更新本轮用户历史元数据。

问候、帮助、澄清等前置回答由原条件路由直达答案节点；明确问答进入原多路检索。节点未私建第二个LangGraph，未替换RRF、Rerank、答案生成实现。关键日志包含模式、历史条数、意图终态、候选数量、同步结果和耗时。

验证：`tests/check_intent_flow.py` 的真实节点与主图mock联调；`tests/check_query_registration.py` 和 `tests/check_query_graph.py` 保留骨架路径验证。
