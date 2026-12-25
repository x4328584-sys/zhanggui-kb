# 查询图与并行合并

- 召回节点只返回自己方向的局部更新。同一并行阶段每个方向只有一个写入者。不得把历史方向结果整包写回，也不得修改输入的嵌套列表或字典。
- `state.py` 的 `merge_retrieval_results` 深拷贝输入。不同方向互相保留，同方向按顺序重试时整体替换，零命中覆盖旧命中。空更新保留已有方向。失败和跳过不得携带命中。
- 保留主图汇合条件。普通向量、HyDE 和图谱均结束后触发一次 RRF，RRF 与 Web 均结束后触发一次重排。轨迹只追加本次节点。
- 参照 `docs/257_merge_retrieval_results方向合并规则.md`。验证 `check_retrieval_state.py`、`check_query_graph.py`，覆盖并行顺序、重试、隔离和汇合次数。
