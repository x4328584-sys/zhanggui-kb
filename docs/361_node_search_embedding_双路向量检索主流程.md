# node_search_embedding：双路向量检索主流程

位置：`app/query_process/agent/nodes/node_search_embedding.py`；`kb/query_process/node_search_embedding.py` 保留兼容导出，主图继续注册同一个函数。

## 输入与输出

输入是共享 `WorkflowState` 的问题、商品范围与检索计划。新字段为 original_query、rewritten_query、item_names、embedding_chunks，兼容原问题命名和 confirmed_entities。实际问题选择与校验见 docs/356。

返回局部更新，不原地修改 state：embedding_chunks、query_dense_vector、query_sparse_vector、单节点 query_node_trace，以及仅含 question_vector 的 retrieval_results 更新。其他并行方向由共享 reducer 合并保留。成功分支结果包含 query、chunks、status=complete 和 elapsed_seconds。

## 流程

1. 提取并校验上下文。若检索计划未启用 question_vector，返回 DIRECTION_DISABLED；若显式 query_execution_mode=stub，返回 STUB_NOT_IMPLEMENTED。这两种情况 status=skipped，清空本方向结果和查询向量，不读取环境配置、加载模型或连接服务。该保留错误码表示本次未执行真实检索，并非实现文件仍为空。
2. 读取共享导入配置，将查询 token 上限设为切片编码上限 BGE_M3_CHUNK_MAX_LENGTH，默认 2048；编码器超长拒绝，不截断。商品列表非空时通过通用转义函数构造 item_name in 过滤。
3. 复用 BGE-M3 模型缓存编码 `[query]`，要求返回各一组 Dense/Sparse，维度与配置一致。模型加载或推理期间每 15 秒打印等待进度。
4. 通过全局 Milvus 管理器复用连接，只读检查集合与索引。Dense 请求匹配实际 COSINE/IP，Sparse 使用 IP；请求构建器继续验证向量数值和稀疏索引。
5. 两路请求各 Top5，WeightedRanker 使用 Dense 0.8 / Sparse 0.2、norm_score=True，最终 Top5。底层 hybrid_search 根据当前切片集合接入版本登记，只查询生效版本。商品范围空时仍保留版本过滤，不读取全部历史版本。
6. 校验并转换命中，写入两处隔离的候选列表及查询向量，供下游 RRF 使用。本节点不执行 RRF、重排或答案生成。

norm_score=True 表示先对不同检索路径的评分进行归一化再加权；0.8/0.2 是贡献权重，不是概率。最终 weighted_hybrid 得分不应解释为原始余弦值。[Milvus Weighted Ranker 说明](https://milvus.io/docs/weighted-ranker.md)

## 零命中、失败与日志

合法零命中返回 complete 与空列表，用于覆盖上一轮残留候选。hybrid_search 返回 None 代表连接、搜索或版本过滤过程失败，节点抛出 RuntimeError；配置、输入、向量或命中结构错误也向上抛出。不会通过“空结果成功”掩盖失败。

开始、关键分支、编码、索引检查、混合检索、结果数、耗时和异常类型/代码位置有日志。仅记录字符数、数量、维度、指标、集合和输出字段；不输出原问题、历史、切片正文、向量、模型响应、完整状态或凭据。对 Milvus 的业务调用为读取；版本登记可能初始化本地登记文件，不能把这一过程表述为零本地文件变更。

## 验证

执行 `.venv/Scripts/python.exe -X utf8 tests/check_search_embedding.py`，使用替身核对请求顺序、实际指标、权重和 TopK、商品过滤、版本参数、返回结构、深拷贝、零命中、错误传播、stub 零外连及日志安全。结合 tests/check_query_registration.py 和 tests/check_query_graph.py 验证兼容注册与共享状态合并。

真实验证必须另行确认本地 BGE 模型、当前 Milvus 集合和版本登记有效，并记录真实命中结果；本文件不声明联网测试已成功。Web 入口目前仍显式采用 stub，单独实现该节点不会把整个查询主图自动变为真实问答服务。
