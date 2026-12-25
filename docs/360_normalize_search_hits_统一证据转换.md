# normalize_search_hits：统一证据转换

位置：`app/query_process/agent/nodes/node_search_embedding.py`。

## 输入与输出

输入为 Milvus 单查询返回值 `result`、集合名、允许的商品名列表，以及关键字参数 `direction`。方向仅允许 `question_vector`、`hyde_vector`，默认 `question_vector`，保留既有调用行为。返回最多 5 个 `RetrievedChunk`，保持后端排序。当前约定外层恰有一个查询列表；合法零命中为 `[[]]`。响应结构或方向不合法会报错。

## 流程

只处理前 Top5 个命中，要求每项是含 entity 字典的对象。主键取 id，缺省取 entity.pk，必须为 INT64 范围整数且不能是 bool；得分取 distance 或 score，必须为有限数值。file_title、item_name、content 必须为非空文本。

命中主键与 entity.pk 必须一致；指定商品范围时，每条命中的商品必须属于该范围，不悄悄丢弃越范围数据。按主键去重，证据 ID 为 `milvus:{collection_name}:{pk}`。填写来源、集合、原生整数主键、浮点得分、`score_type=weighted_hybrid`；`retrieval_directions`、`source_ranks`、`source_scores` 三项统一使用传入的方向。同一真实切片在两路召回的证据 ID 不变，便于后续融合识别重复命中。

可选保留 source_chunk_id、parent_title，以及 metadata 中的字符串 import_version；不复制向量和全部内部 metadata。函数只创建新证据对象，不修改响应。多个重复主键会使结果不足 5 条，不补造候选。

## 日志

`@log_step` 记录生命周期和失败类型/位置；INFO 仅记录输出数量与目标 TopK，不输出标题、正文、商品名、分数列表或完整命中对象。

## 验证

使用 `tests/check_search_embedding.py` 的结果转换用例，覆盖排序、去重、主键/得分合法性、越商品范围拒绝、正常零命中及非法形状。`tests/check_search_embedding_hyde.py` 另验证 HyDE 方向标签及默认方向兼容；未知方向直接拒绝。修改返回对象后原始响应应保持不变；节点另行 deep copy 结果，保证 embedding_chunks 或 hyde_chunks 与其分支 chunks 不共享可变列表。
