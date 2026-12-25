# 评估时限制 Web 检索

入口为 `QueryContext.allow_web_search`，消费方为 `kb/query_process/node_item_name_confirm.py`。该标记仅控制外部网页搜索。使用真实查询时仍可能访问已配置的 Milvus、意图、HyDE 和答案模型服务。

1. 默认值为 `True`，确认节点直接返回意图引擎生成的计划，不改变线上行为。
2. 本地知识库评估将它设为 `False`。意图引擎确认后会重新生成 `retrieval_plan`，确认节点此时从计划的 `enabled_directions` 中移除 `web_search`，在新的局部更新字典中保留其它方向、Top K 及上下文预算。不改写传入的状态。
3. 单题仍经过 Web 节点以满足图的汇合条件。该节点在加载搜索配置前返回 `skipped/DIRECTION_DISABLED`。复杂题规划器收到 `use_web=false`，会拒绝试图重开的计划，降级单题仍受原计划约束。执行器对子题方向再取父计划交集。

确认节点在 INFO 记录是否应用限制及剩余方向数，不记录检索词或 API 配置。

离线验证运行 `.venv/Scripts/python.exe -X utf8 tests/check_eval_pipeline.py -v`。检查编译后主图的单题和并行子题都不加载 Web 配置，手动开启 Web 后只调用搜索替身，同时验证 baseline 与 recall 两组预算在方向过滤后保留。
