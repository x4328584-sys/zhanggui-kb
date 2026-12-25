# node_query_kg：知识图谱查询占位节点

位置：`kb/query_process/node_query_kg.py`。函数和主图注册名均为 `node_query_kg`，真实业务按用户要求最后实现。

输入：共享 `WorkflowState`，读取 `rewritten_question` 或 `original_question`；可选 `retrieval_plan.enabled_directions` 控制 `knowledge_graph` 方向是否启用。

输出：局部更新 `query_node_trace=["node_query_kg"]` 和 `retrieval_results.knowledge_graph`。后者包含查询问题、空 `chunks`、`status="skipped"` 以及错误码。启用但未实现时为 `STUB_NOT_IMPLEMENTED`，计划禁用时为 `DIRECTION_DISABLED`。

流程：`recall_stub` 判断该方向是否启用并构造占位结果 → `stub_update` 附加节点轨迹 → 返回局部更新。原输入不修改，其他方向结果由共享状态 reducer 保留。未连接图数据库，不生成虚假实体、分数或切片。

日志：INFO 记录节点开始、方向、启用分支、跳过状态、结果数量 0、骨架标记、完成和耗时。失败 ERROR 仅记录异常类型、代码位置和耗时，不输出查询正文或完整状态。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py` 覆盖正式注册名、调用轨迹、启用/禁用两种占位结果、输入不变及生命周期日志。原基础骨架兼容验证：`tests/check_query_stubs.py`。
