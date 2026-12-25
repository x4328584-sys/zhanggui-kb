# _merge_document：同切片来源合并

实现：`app/query_process/agent/nodes/node_rrf.py`，仅由 weighted_rrf 调用。

输入为聚合器持有的目标副本 target 和另一路相同身份的 candidate；无返回值，仅修改 target。调用方已经深复制原始上游文档，因此不会修改 state 或来源列表。

先调用 `_check_same_document` 验证正文、标题、商品名和版本不存在冲突，再将 target 缺少的字段从 candidate 深复制补入。source_ranks 和 source_scores 按来源键合并，retrieval_directions 合并去重并保持出现顺序。目标已有正文或普通业务字段不被覆盖。

同一路的重复文档在 weighted_rrf 中仅校验内容后跳过，不调用此合并函数；首次名次因此不会被后续重复项覆盖。此函数用于跨来源合并，来源字段容器形状由 `_validate_provenance` 预检。

不独立打印逐文档日志；数量和失败信息由 weighted_rrf 的日志覆盖，异常不携带业务正文。

验证：tests/check_rrf.py 覆盖跨路来源合并、同路首次名次、缺失字段补齐、正文冲突失败与深复制隔离。
