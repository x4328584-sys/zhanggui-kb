# step_2_search_embedding_hyde：假设增强召回

位置：`app/query_process/agent/nodes/node_search_embedding_hyde.py`。

## 输入与输出

输入问题 `query`、假设文档 `document`、商品名列表 `item_names` 和 `HyDEConfig`。返回共享搜索结果：真实切片 `chunks`、查询 Dense 向量 `dense`、Sparse 向量 `sparse`。

此函数不调用生成模型，不写 MongoDB 或 Milvus，不修改全局状态。即使假设文档是模型生成的，返回证据的 `content` 仍来自实际 Milvus 文档。

## 流程

再次校验问题与商品范围；假设文档须为非空字符串并符合字符上限。构造 `query + "\n\n" + document.strip()`，一次编码组合文本，而不是分别编码后平均向量。

调用 `perform_embedding_search(..., direction="hyde_vector")`，共享 BGE-M3 单例、线程锁、安全商品过滤、索引兼容检查、生效版本过滤、加权融合及 Top5 规则。没有商品名时查询全部生效切片；有商品名时保留该范围限制。

组合文本超过 BGE tokenizer 上限会报错，不截断问题或假设。返回结果中的 `retrieval_directions`、`source_ranks`、`source_scores` 均使用 `hyde_vector`；同一 Milvus 切片在两条召回分支的 `evidence_id` 保持一致，便于后续融合去重。

## 日志

生命周期由 `@log_step` 记录。INFO 仅记录问题与假设字符数、商品数和检索阶段；编码等待使用 HyDE 节点名报告。共享检索记录集合、维度、结果数量和失败，不输出组合文本、向量或假设正文。

## 验证

`tests/check_search_embedding_hyde.py` 替换共享搜索，断言组合格式及 direction 正确，输出保持真实命中内容，不把假设当作切片；覆盖空/超长假设及检索失败传播。共享检索本身由 `tests/check_search_embedding.py` 验证过滤与索引行为。真实只读检索及外部生成由 `tests/check_search_embedding_hyde_live.py` 单独验收。
