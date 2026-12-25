# select_hybrid_entity：混合得分与候选决策

实现：`app/query_process/dialogue/alignment.py`。

## 输入与输出

输入已按得分降序、按 item_id 去重的候选列表、原始 Top3 命中数、`AlignmentConfig`；返回 `(确认列表, 未确认候选列表)`。

## 流程

第一名必须同时达到绝对分阈值与领先第二名的 margin，才自动确认一项。若没有第二名，以零作为对照，但当原始 Top3 全部被同一主体的不同文档占满时，不能认定不存在竞争主体；此时仍返回待用户确认候选。

分数来自 Dense/Sparse 0.8/0.2 的 WeightedRanker，`norm_score=True`。这是融合相关性得分，不能解释成“匹配概率 90%”。机制依据 [Milvus WeightedRanker 文档](https://milvus.io/docs/weighted-ranker.md)。不满足阈值时保留最多 3 个有来源候选；零候选不生成虚构主体。

## 日志与验证

记录候选数、是否自动确认和是否单主体占满召回，不记录实际分数/正文。mock 覆盖高分大领先、低分、相近分、只有一个命中和三条重复文档，不将模糊结果当已确认结果。
