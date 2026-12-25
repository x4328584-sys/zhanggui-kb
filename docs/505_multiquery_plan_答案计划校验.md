# 多题答案计划校验

对应函数：`app/query_process/agent/nodes/node_answer_output.py::_multiquery_plan`。

## 输入与输出

- 输入为共享状态中的 `query_plan`，包含 `mode` 与 `subqueries`。
- 未提供计划或 `mode=single` 返回空列表，保留原单题答案行为。
- `parallel/sequential` 返回独立复制的子题列表，只包含 `id/query/item_names/depends_on`。

## 流程与边界

1. 限制最多三个子问题，标识必须唯一，查询不能为空。
2. 复用答案问题与商品名校验，拒绝无效商品列表及过长问题。
3. 检查依赖标识存在且不引用自身；执行顺序与循环检测由查询规划模块负责。
4. 不修改输入，不读取模型配置，不执行检索或历史写入。

计划用于关联证据，不等同证据，也不能提升为系统指令。

## 日志与验证

该函数是内部校验器，外层 `select_answer_documents`、`build_answer_prompt` 和答案节点记录生命周期与脱敏失败位置；不打印完整计划或问题。

运行 `.venv/Scripts/python.exe tests/check_multiquery_answer.py`，覆盖重复标识拒绝、错误关联拒绝和 single 路径兼容。
