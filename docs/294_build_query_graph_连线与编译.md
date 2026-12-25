# build_query_graph：查询主图连线与编译

位置：`kb/query_process/main_graph.py`。

输入：无。输出：已编译的 `CompiledStateGraph`；所有节点使用共享 `WorkflowState`。保留旧 `create_query_graph()` 仅初始化与注册的行为。

流程：调用 `create_query_graph()` → 添加 START 与意图确认节点的边 → 添加条件路由 → 添加两个等待全部上游的汇合点 → 答案输出连接 END → `compile()` 返回。

第一个汇合点用 `add_edge(["node_search_embedding", "node_search_embedding_hyde", "node_query_kg"], "node_rrf")` 等待本地三路召回齐全；第二个用 `add_edge(["node_rrf", "node_web_search_mcp"], "node_rerank")` 等待 RRF 和联网结果齐全。列表形式的上游屏障保证每个汇合节点单次执行，不能替换成多个独立的触发边。

`retrieval_results` 依靠现有 reducer 按方向合并，`query_node_trace` 依靠列表追加记录节点轨迹。并行分支不写同一个普通字段、不原地修改输入；轨迹列表的并行节点顺序不代表墙钟时间的完成顺序。

```python
import asyncio
from kb.query_process.main_graph import build_query_graph

graph = build_query_graph()
result = asyncio.run(graph.ainvoke({
    "task_id": "query-flow-check",
    "original_question": "测试查询流程",
    "query_execution_mode": "stub",
}))
```

图中包含异步确认与 MCP 节点，使用 `ainvoke` / `astream`。编译不会发起模型、Milvus、MCP 或图数据库请求。上例显式 stub、未注入历史工具，执行时问题向量与 HyDE 都不会初始化模型或联网，正常结束为 `retrieval_status=stub_complete`、`answer_status=stub`，不能表示真实问答成功。

当前连接已登记的八个节点，正常路线从确认扇出问题向量、HyDE、图谱与 Web 四路。Web 默认测试模式不变；RRF 已另行实现两路向量排序，图谱、重排与答案生成仍待完成。RRF 等待图谱节点的既有边保留，但图谱结果不进入本次评分。

日志：构建开始、注册数量、分流数量、汇合点数量、编译完成与耗时；失败仅记录类型、代码位置和耗时。日志输出由调用入口统一配置。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_graph.py` 运行真实编译图，覆盖完整路线、短路、汇合、状态合并、异常传播；`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py` 回归原初始化与注册接口。
