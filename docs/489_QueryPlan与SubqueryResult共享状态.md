# 查询规划与子查询共享状态

实现：`state.py` 的 `QueryPlanStep`、`QueryPlan`、`SubqueryResult`、`WorkflowState` 新字段。

## 输入与输出

原有 `retrieval_plan` 表示可用检索方向；新 `query_plan` 表示本轮用户问题如何拆分，两者不互相替代。

- `query_plan.mode`：`single`、`parallel` 或 `sequential`。
- `subqueries`：最多 3 项，每项含 `id/query/item_names/depends_on/use_hyde/use_web`。
- `subquery_results`：按子问题编号保存 `id/query/item_names/status/docs/depends_on/dependency_evidence_ids`，失败可包含 `error_code`。状态为 `complete/failed/blocked`。
- `dependency_quotes`：可选内部摘录列表，每项含 `subquery_id/evidence_id/quote`，保存已回查的连续原文，供答案上下文裁剪后核对引用是否仍覆盖前置事实；不加入公开响应。
- `evidence_coverage`：按编号保存 `supported/missing/failed/blocked`。
- `query_round`：已执行的依赖轮次，由执行器维护；规划节点初始化为 0。

## 数据流与边界

规划节点和子查询执行节点顺序写入新字段。执行器内部并发结果先在本地归集，再一次返回，`subquery_results` 不配置 reducer。所有节点返回局部更新，不原地修改父状态。

`supported` 仅表示该子问题取得了经过筛选、可供参考的检索证据，不代表所有事实已核验，也不代表每个问题条件都已覆盖。生成答案仍需根据证据明确不足。

`dependency_evidence_ids` 只能指向真实召回文档，HyDE 假设不属于证据。商品范围限制与依赖校验由 `validate_query_plan` 执行，TypedDict 本身不提供运行时校验。

## 日志与验证

类型定义不记录日志，规划及执行节点只记录编号、数量、状态、耗时和固定错误代码。运行 `.venv/Scripts/python.exe tests/check_query_plan.py` 验证计划边界和输入不变性；执行器另做主图集成检查。
