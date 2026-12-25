# _valid_score：相关性分数校验

实现：`app/query_process/agent/nodes/node_rerank.py`。

## 输入与输出

输入任意值，输出布尔值。有效值必须为实数、有限、介于 0 和 1（含边界），且不能是布尔值。

## 流程

先检查类型和范围，再检查有限性。拒绝字符串、None、NaN、Infinity 和超范围数值。供 `score_documents` 与 `dynamic_top_k` 共同使用，避免排序或阈值判断接受异常分数。

## 日志及验证

纯校验函数不记录输入数值；调用方出现错误时由 `log_step` 记录异常类型与位置。`tests/check_rerank.py` 覆盖模型输出及动态截断输入的非法类型、范围、有限性与边界。
