# perform_embedding_search：共享双路检索

位置：`app/query_process/agent/nodes/node_search_embedding.py`。

## 输入与输出

输入为待编码文本 `query`、商品名称列表 `names`、`ItemRecognitionConfig` 及关键字参数 `direction`。方向仅允许 `question_vector`、`hyde_vector`，默认 `question_vector`，保留原问题检索的默认行为。节点调用前应通过 `extract_search_context` 校验业务输入；本函数继续依赖编码器和过滤工具校验各自输入。

返回 `{"chunks": [...], "dense": [...], "sparse": {...}}`。`chunks` 默认最多 5 条，实验时由 `branch_top_k` 控制。Dense/Sparse 是本次查询文本的向量。状态回填由调用节点完成。

## 流程

1. 校验方向；有商品名时构造安全的 `item_name in [...]` 过滤，无商品名时查询全部生效切片。
2. 复用 BGE-M3 缓存实例一次编码，同时生成 Dense 与 Sparse；超出 tokenizer 长度上限时拒绝，不截断文本。
3. 校验只返回一组向量、Dense 维度与配置一致；取得共享 Milvus 客户端。
4. 只读检查实际集合字段和索引，Dense 使用实际 COSINE 或 IP，Sparse 必须为 IP。已有 IP 索引依赖项目 Dense 单位化保持余弦排序语义，不修改索引。
5. 调用 `search_encoded`。默认两路各取 Top5，以 `(0.8, 0.2)` 权重及 `norm_score=True` 融合，最终最多 5 条。复用版本登记，附加生效版本过滤和强一致检索。
6. `None` 代表搜索失败并抛出异常；`[[]]` 是正常零命中。通过 `normalize_search_hits(..., direction=direction)` 生成方向正确的证据。

函数不创建集合、不插入向量、不清理旧版本，也不关闭进程共享客户端。`score` 为融合评分，不应作为原始余弦相似度解释。

## 独立设置初筛与融合

`search_encoded` 接收客户端、配置、商品范围、已经校验的 Dense 和 Sparse、索引距离类型及方向，返回标准化切片列表。正常查询和 HyDE 都走该函数。评测可复用同一题的向量，每组仍独立查询。商品与生效版本限制对两路同时生效。

[QueryTuning](../app/query_process/tuning.py) 在当前请求的上下文生效。未设置 `ann_candidate_k` 时，两路沿用融合返回数。设置整数时两路共享上限，设置二元组时分别控制 Dense 和 Sparse，均不得小于融合返回数。[Milvus 客户端](../kb/milvus_client.py) 的 `dense_limit`、`sparse_limit` 分别传入两条 AnnSearchRequest，旧调用省略它们时回退到 `limit`。权重按 Dense、Sparse 顺序提供，非负且和为 1。

`branch_top_k` 控制每个分支混合检索的最终返回数，`rrf_top_k` 控制多分支合并后的上限。单分支只有 8 条命中时，把 RRF 上限从 10 调到 20 不会产生新候选。验证见 [check_recall_tuning.py](../tests/check_recall_tuning.py) 和[第一阶段对照](第一阶段召回调优.md)。

## 日志

`@log_step` 记录开始、完成、耗时、异常类型及位置。阶段日志包含方向、TopK、权重、商品数量和版本过滤状态；模型编码期间由 `search_stage` 每 15 秒报告等待。集合检查及结果转换记录结构、维度和数量，不记录正文、商品名、向量、过滤表达式、凭据或模型响应。

## 验证

运行 `tests/check_search_embedding.py` 验证默认方向、Top5、权重、IP/COSINE 适配、商品过滤、版本过滤及错误/零命中区别；运行 `tests/check_search_embedding_hyde.py` 验证 HyDE 复用时三项方向标记均为 `hyde_vector`，且不改变默认问题检索。离线测试替换编码器和网络调用；真实检索由单独 live 脚本验证，不能将离线通过视为外部服务通过。
