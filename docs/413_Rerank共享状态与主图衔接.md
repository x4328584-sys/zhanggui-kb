# Rerank 共享状态与主图衔接

实现：`state.py`、`app/query_process/agent/nodes/node_rerank.py` 和兼容模块 `kb/query_process/node_rerank.py`。

## 输入与输出

新增 `RerankedDocument` 类型及 `WorkflowState.reranked_docs`。该列表用于需要统一 text/title/doc_id/chunk_id/url/source 的后续逻辑；`reranked_chunks` 继续满足现有证据合同。

`reranked_docs.score` 表示模型重排分，原分数另存 retrieval_score；`reranked_chunks.score` 保持原意义，仅新增 rerank_score。已有 rrf_score/source_scores/source_ranks/metadata 等信息继续保留，避免将不同阶段分数混用。

## 衔接流程

主图原有关系保持：普通向量、HyDE 和图谱分支汇合后进入 RRF；RRF 与网络分支共同完成后进入 Rerank；Rerank 的局部更新交由 LangGraph 合并，再供答案节点使用。RRF 当前只融合两路向量结果，网络候选在本节点加入。

图谱、意图业务与答案生成仍有骨架；Web 默认显式 stub 模式，不因本节点实现就自动切换完整真实问答。`kb/query_process/nodes.py` 的历史骨架保留用于早期流程测试，正式注册使用独立节点模块。

旧 retrieval_plan 中的重排占位参数不决定本节点截取策略，最大数量读取全局 MAX_TOPK，保证最多十条。明确的当前空结果、失败/跳过分支不会回退到旧网络候选。

## 日志及验证

记录节点执行轨迹、各路候选数量、汇合后评分及输出数量，不能打印整个共享状态。节点输出深拷贝确保源字段和两份输出之间无共享可变对象。

`tests/check_rerank.py` 验证真实 StateGraph 的 RRF/Web 并行汇合与字段流转；`tests/check_query_graph.py`、`tests/check_query_registration.py`、`tests/check_query_runner.py`、`tests/check_retrieval_flow_state.py` 验证原主图、执行器和状态兼容。结果见 [验收记录](414_Rerank三阶段实现与验收.md)。
