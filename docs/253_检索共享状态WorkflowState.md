# 检索流程共享状态

后续流程图适配：新增意图澄清、主体确认、HyDE、检索计划、重排、上下文及回答引用字段，完整阶段对应见 258 号文档；RetrievedChunk 已扩展为多来源证据结构。以下为初版字段说明，新增字段以 state.py 和 258–261 号文档为准。

2026-11-04 历史调用扩展：新增 `history_user_saved: bool`，由确认节点返回，表示本轮用户消息已同步到 MongoDB，不代表助手回答已归档。Web 将 Mongo 文档 text 映射为 chat_history[].content，依旧只放先前消息；原问题独立存放。存储客户端通过 QueryContext/Runtime 注入，绝不写入状态。详见 [调用链](349_kb002_Web与确认节点调用链.md)。

本次只定义检索所需状态和并行结果合并规则，不实现问题改写、检索、融合、重排或回答节点，不访问模型、MinIO 或 Milvus。

定义位于 state.py。RetrievalGraphState、ImportGraphState 均是 WorkflowState 的别名，同一类型可传入 StateGraph。共享状态指一次图执行内由框架管理的逻辑状态，不是跨用户共用的可变全局字典；每次问题创建独立状态，节点读取快照并返回局部字段更新，不原地修改列表和字典。

| 字段 | 输入/输出及用途 |
|---|---|
| task_id | 单次请求标识，复用现有字段；未来检索入口负责调用 validate_task_id 校验 |
| session_id | 对话会话标识，可选，与单次请求标识分开 |
| original_question | 用户原始问题；后续改写不得覆盖此字段 |
| rewritten_question | 问题改写结果，尚未运行该阶段时不必提供 |
| chat_history | 按时间先后排列的 ChatMessage 列表；仅放历史，不自动追加当前问题 |
| query_dense_vector / query_sparse_vector | 单个主查询的稠密/稀疏向量；多路并行节点不得同时写这两个字段，分支向量优先作为节点局部变量 |
| retrieval_results | 按方向名称分组的 RetrievalBranchResult，由 reducer 合并；方向示例 original_dense、rewritten_sparse、item_search |
| retrieved_chunks | 后续单一汇总节点产出的融合/去重切片，与导入流程 chunks 分开 |
| retrieval_status | pending / running / complete / partial / failed，由入口或单一协调节点写入 |
| retrieval_warnings | 脱敏提示列表，由单一汇总节点写入 |

TypedDict 是结构声明，不是运行时校验器，也不会自动生成默认值。后续检索入口仍需校验原问题、历史消息和阶段必需字段。本次不额外增加入口函数。

初始化示例：

```python
from state import RetrievalGraphState

initial = RetrievalGraphState(
    task_id="query-001",
    session_id="conversation-001",
    original_question="这个网关怎么连接？",
    chat_history=[{"role": "user", "content": "我在看网关配置说明。"}],
    retrieval_results={},
    retrieval_status="pending",
    retrieval_warnings=[],
)
# 后续主图使用 StateGraph(RetrievalGraphState)。
# 节点只返回局部更新，例如 {"rewritten_question": "网关如何连接？"}。
```

状态里不放 API Key、数据库客户端、模型对象或网络会话。日志只记录阶段、数量和耗时，不记录完整状态、问题、历史消息或切片正文。每个方向只有一个写入节点；原问题/改写问题/历史/最终列表等普通字段不能在同一步由多个分支同时写入。

新问题使用新状态；未来若引入 checkpoint，不可直接以空字典更新 retrieval_results 期望清空旧结果：空字典表示无局部更新，需另行设计按请求标识隔离或显式重置。当前没有新增持久化检索会话。

验证：tests/check_retrieval_state.py 使用真实 StateGraph 测试并行局部更新、原问题与历史保留、请求隔离；tests/check_state.py 回归原导入状态。
