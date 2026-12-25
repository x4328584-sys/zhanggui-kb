# create_query_graph：查询主图初始化与节点注册

位置：`kb/query_process/main_graph.py`。

输入：无。初始化时无需问题、历史记录、环境密钥或远程连接。

输出：新的 `StateGraph` 构建器，状态类型为 `WorkflowState`，已注册八个查询节点。`RetrievalGraphState` 是同一状态类型的别名。

流程：创建 `StateGraph(WorkflowState, context_schema=QueryContext)` → 调用 `register_query_nodes(builder)` → 返回构建器。每次调用创建独立图，不共享可变的图对象。节点继续通过返回局部更新交给 LangGraph 合并，不原地修改输入状态。QueryContext 只承载运行依赖；默认不连接外部服务，Web 可注入历史工具供确认节点使用。

当前八个节点：`node_item_name_confirm`、`node_search_embedding`、`node_search_embedding_hyde`、`node_web_search_mcp`、`node_query_kg`、`node_rrf`、`node_rerank`、`node_answer_output`。图谱使用用户指定的新名称；旧 `node_knowledge_graph` 模块保留兼容，不重复注册。

本函数只完成初始化与注册，不添加入口、结束边、条件边或并行汇合边，不编译执行。现已另提供 [build_query_graph](294_build_query_graph_连线与编译.md) 完成连线与编译；问题向量、HyDE 和 RRF 节点均支持显式 stub 跳过真实业务，重排和答案生成仍为骨架。异步确认节点及 MCP 节点要求主图使用 `ainvoke` / `astream`；HyDE 与 RRF 为同步节点，不增加异步节点计数。

```python
from workflow_logging import configure_logging
from kb.query_process.main_graph import create_query_graph

configure_logging()
builder = create_query_graph()
# 后续在此添加边与路由，再编译；当前构建器还不能作为完整流程执行。
```

日志：INFO 记录开始、共享状态初始化、登记节点数、阶段、完成和耗时。失败保留原异常，ERROR 只记录类型、代码位置与耗时。初始化不配置或重置调用方日志；需要终端/文件日志时由入口调用 `configure_logging()`。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py`。检查实际 StateGraph 的共享状态、八个唯一节点、独立构建器、无图边及路由、注册重名检查、节点局部更新和同步/异步日志。仅离线验证，不代表真实检索端到端测试。
