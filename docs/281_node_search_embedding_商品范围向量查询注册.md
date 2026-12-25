# node_search_embedding：商品范围向量查询

实际实现：`app/query_process/agent/nodes/node_search_embedding.py`。原路径 `kb/query_process/node_search_embedding.py` 直接转导出同一个函数，主图注册名仍为 `node_search_embedding`。

## 输入与输出

输入为共享 `WorkflowState`：问题按 `rewritten_query`、`rewritten_question`、`original_query`、`original_question` 顺序读取；商品范围优先使用 `item_names`，缺失时从 `confirmed_entities` 取名称。范围为空表示查询全部生效切片，非法范围会报错。

真实执行返回局部更新：`embedding_chunks`、`query_dense_vector`、`query_sparse_vector`、`query_node_trace` 和 `retrieval_results.question_vector`。不原地修改输入状态，也不覆盖其他检索方向。共享状态新增 `original_query`、`rewritten_query`、`item_names`、`embedding_chunks` 四个字段，已有问题命名继续兼容。

## 流程与边界

1. 校验问题与商品范围。显式 `query_execution_mode=stub` 或禁用 `question_vector` 时返回空的 skipped 结果，不加载模型、连接 Milvus 或读取检索配置。
2. 读取共享 BGE-M3 和切片集合配置。查询编码长度复用 `BGE_M3_CHUNK_MAX_LENGTH`，默认 2048 token；超长由编码器明确拒绝，不静默截断。
3. 单次 BGE-M3 编码生成 Dense/Sparse；只读检查实际集合字段、主键、维度和索引指标。
4. 商品名经安全转义构造过滤表达式，底层合并生效版本过滤。Dense 使用集合实际 COSINE 或 IP，Sparse 使用 IP。
5. 两路候选各取 Top5，按 Dense 0.8 / Sparse 0.2 和 `norm_score=True` 加权融合，最终最多 5 条。权重表示两路得分贡献，不代表准确率或命中概率。
6. 转成统一证据结构，正常零命中返回 complete 与空列表；服务异常和响应校验失败抛出异常，不伪装成成功的零命中。

本节点已提供真实检索实现并通过真实模型和服务器验收，见 [验收记录](363_向量检索节点真实验收.md)。目前 Web 主流程仍显式使用 stub，因此页面流程验证不会自动调用真实模型和数据库。

## 日志与验证

生命周期记录开始、完成、耗时和失败类型/位置；阶段日志记录数量、集合、维度、指标、TopK 和权重，模型加载或推理等待每 15 秒提示一次。问题、商品名称、正文、向量、凭据和完整状态不写入日志。

离线验证入口：`.venv/Scripts/python.exe -X utf8 tests/check_search_embedding.py`。注册兼容检查继续使用 `tests/check_query_registration.py`，主图骨架检查使用 `tests/check_query_graph.py`。离线脚本使用模型、数据库和版本登记替身；真实只读验收入口为 `tests/check_search_embedding_live.py`。

函数独立说明见 docs/356–361：输入提取、配置、等待进度、集合检查、命中转换与节点主流程。

