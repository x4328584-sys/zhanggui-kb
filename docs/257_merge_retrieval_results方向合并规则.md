# merge_retrieval_results：并行检索结果合并

输入：current 与 update 两个“方向名称 → RetrievalBranchResult”字典。输出：深拷贝后的合并字典，不修改任一输入及其嵌套数据。由 Annotated 绑定到 WorkflowState.retrieval_results，供 LangGraph 自动调用。

流程：校验方向非空且无首尾空白，分支具有有效 query、列表 chunks 和合法 status，切片项是字典；失败/跳过分支不得有命中。随后复制 current，再按方向覆盖 update。仅作分支结构检查，不代替后续切片适配和用户输入校验。

不同方向同时写入时互不覆盖；同方向按顺序重试替换原结果，不采用列表累加，避免重复命中。同方向空结果也覆盖旧命中；空更新字典不清空整个状态。同一步禁止多个节点写同一方向键，否则后写覆盖的结果不可作为业务保证；每个方向需有唯一写入节点。

日志：log_step 记录开始、结束、耗时及失败类型/位置；DEBUG 记录更新方向数、总方向数、命中总数，不打印方向文本、query、正文或完整状态。

验证：tests/check_retrieval_state.py 检查真实并行图合并、不同方向交换顺序结果一致、重复合并不累加、零命中替换、深拷贝隔离以及非法更新拒绝。无外部 API 调用。

[Web 节点](379_node_web_search_mcp_真实节点主流程.md)在有搜索词的同状态重试中，用空切片覆盖零命中、失败或缺失配置时的旧网页，两个兼容字段同步清空。验证命令为 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_web_search_mcp.py`，使用合成命中，保留并行向量方向的结果。
