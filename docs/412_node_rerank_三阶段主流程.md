# node_rerank：合并、模型评分与动态截取

实现：`app/query_process/agent/nodes/node_rerank.py`；原 `kb/query_process/node_rerank.py` 重新导出同一实现，已有节点注册路径继续可用。

## 输入与输出

输入：共享 `WorkflowState` 中的改写问题、`rrf_chunks` 和 Web 搜索候选/分支。

返回局部更新：

- `reranked_docs`：标准化文档，包含 text/title/doc_id/chunk_id/url/source，`score` 和 `rerank_score` 都是本次模型分；原 score 如存在，另存 `retrieval_score`。
- `reranked_chunks`：兼容现有证据列表，保留原 score，新增 `rerank_score`；Web 无本地主键时不放 chunk_id。
- `query_node_trace`：本节点执行记录，由 WorkflowState 的 reducer 合并。

两份文档列表互相独立，不原地修改传入状态、上游结果或原文。字段关系见 [共享状态](413_Rerank共享状态与主图衔接.md)。

## 流程

1. 显式 `query_execution_mode="stub"` 时记录候选数并返回空输出，保持骨架测试不加载模型。
2. `merge_documents` 清洗、合并和标准化候选。没有有效候选时直接清空本节点结果，跳过配置、问题提取与模型加载。
3. `extract_rerank_query` 提取查询；`score_documents` 用本地模型分批评分并稳定排序。
4. `dynamic_top_k` 按全局最多十条及相邻分数断崖截取。
5. 回填标准输出与兼容输出；不强制为某一来源保留名额。

评分失败或结构错误向上抛出，不伪造评分、不返回半批结果。空输出属于有效结果，下游应按无证据情况处理。

## 配置与日志

根目录 `.env` 使用 `RERANKER_MODEL_PATH`；设备/精度/批次/长度参数分别为 `RERANKER_DEVICE=auto`、`RERANKER_USE_FP16=true`、`RERANKER_BATCH_SIZE=4`、`RERANKER_MAX_LENGTH=1024`，缺失时采用这些默认值。CPU 使用 FP32；本地模型只加载一次并复用。单例作用于当前进程，不跨多个服务进程共享显存。

节点记录开始、骨架/空候选等关键分支、各阶段数量、输出字段、耗时与失败。加载、锁等待和推理超过十五秒时有定期进度。日志不打印问题、正文、模型响应、凭据或链接。

## 验证

离线入口：`.venv/Scripts/python.exe -X utf8 tests/check_rerank.py`。

真实入口：`.venv/Scripts/python.exe -X utf8 tests/check_rerank_live.py`，调用已配置的检索/HyDE/Web服务及本地模型，只读远程向量数据库；外部服务调用按现有账户计费。

具体结果与日志见 [验收记录](414_Rerank三阶段实现与验收.md)。
