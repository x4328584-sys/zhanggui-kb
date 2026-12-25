# node_search_embedding_hyde：节点主流程

主实现：`app/query_process/agent/nodes/node_search_embedding_hyde.py`。节点使用共享 `WorkflowState`，返回局部更新，由 LangGraph 合并；不原地修改传入状态。

## 输入与输出

读取改写问题/原问题、`item_names` 或 `confirmed_entities`、检索计划和执行模式，输入优先级及校验与问题向量节点一致。

成功新增 `hypothetical_answer`、`hyde_embedding_chunks`（业务别名）、`hyde_chunks`（兼容字段）、`hyde_dense_vector`、`hyde_sparse_vector`；写入 `retrieval_results["hyde_vector"]` 的 query、真实 chunks、status、elapsed_seconds，并追加自身节点轨迹。分支中的 query 保留用户的完整检索问题，组合编码文本不作为证据字段返回。失败或跳过时两个列表别名同时清空。

`hyde_embedding_chunks`、`hyde_chunks` 与分支 chunks 分别深复制，避免后续改动相互影响。假设文档只保存在专用辅助状态字段，不加入证据列表、最终答案、助手历史或向量数据库。

## 分支与步骤

1. 先校验共享输入，再准备清空本次 HyDE 输出的局部更新，防止重试保留旧假设或旧向量。
2. 禁用 `hyde_vector` 时返回 `skipped/DIRECTION_DISABLED`；显式 `query_execution_mode="stub"` 时返回 `skipped/STUB_NOT_IMPLEMENTED`，两者均不调用外部服务。
3. 加载配置。缺少模型接口、密钥或模型名时返回 `skipped/HYDE_NOT_CONFIGURED`。
4. 生成假设文档，然后以问题与假设的组合进行双路检索；正常零命中仍为 `complete`，切片为空。
5. 配置、生成、检索阶段异常分别返回 `failed` 和 `HYDE_CONFIG_FAILED`、`HYDE_GENERATION_FAILED`、`HYDE_RETRIEVAL_FAILED`，清空本分支假设与向量；不伪造命中，也不改写其他方向结果。

输入校验位于可恢复业务阶段之前，非法共享输入会直接抛出；不是所有程序错误都降级为成功。业务阶段失败返回明确失败分支，使其他召回方向仍可保留已有结果。

## 主图与当前边界

单问题主图并行执行普通向量、HyDE、图谱占位和 Web。本地三路完成后进入 RRF，只有普通向量与 HyDE 计分。RRF 与 Web 汇合后重排。多题执行器在每个子题内独立融合与重排。

主图使用 `node_search_embedding_hyde_async`。配置读取与检索分别卸载给工作线程，模型 HTTP、重试和取消通过 `generate_answer` 异步处理。输入为改写问题及标准名数组，模型消息和同步路径相同。非流式输出拒绝截断、工具调用、空正文及思考内容，配置的时限覆盖全部模型重试。HTTP 等待每 15 秒输出进度，不记录请求正文。取消直接传播，其余生成故障降级为分支失败。同步入口继续使用原有传输和响应校验。

Web 骨架模式仍可离线验证全图。真实节点调用需启用方向并避免显式 stub；生成需要可用的兼容 LLM，检索需要本地 BGE-M3、Milvus 和正确生效版本登记。单次 HTTP 超时不等于总耗时上限，详情见配置说明。

## 日志

记录节点开始、跳过原因、生成与检索阶段、等待进度、结果数量、输出字段及耗时。失败仅记录阶段、异常类型、文件/行号/函数位置，不输出问题、假设文档、模型响应、完整状态、密钥、URL 或异常正文。

## 验证

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\python.exe -X utf8 tests/check_search_embedding_hyde.py
.\.venv\Scripts\python.exe -X utf8 tests/check_search_embedding.py
.\.venv\Scripts\python.exe -X utf8 tests/check_query_graph.py
```

检查跳过不联网、阶段失败仅更新 HyDE、成功局部回填、输入不变、证据与假设分离、方向标签、两类列表独立、四路汇合只运行一次及日志脱敏。真实验收运行 `tests/check_search_embedding_hyde_live.py` 并独立记录结果；不能用离线模拟或全图 stub 日志证明生成和远程检索成功。
