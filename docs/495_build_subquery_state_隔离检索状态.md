# build_subquery_state：隔离检索状态

输入为父 WorkflowState、已校验子查询和本次检索语句；输出独立字典，仅含商品范围、检索配置、问题别名和运行标识。

复制父检索配置后按子题开关选择普通向量、HyDE、Web。历史清空，不继承父级旧检索结果，也不修改父问题。直接使用规划校验后的商品范围，仅[开放换购](491_validate_query_plan_严格范围与依赖校验.md#开放换购)允许新机选购子题从已确认旧机范围转为目录检索。

INFO 记录子题编号和方向数，不记录问题或正文。运行 `tests/check_multiquery_execution.py` 的 isolation_checks 验证两题不会互相覆盖或继承旧资料。
