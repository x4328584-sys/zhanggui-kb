# HyDE 节点验收（2026-11-04）

## 实现与输入输出

入口：`app/query_process/agent/nodes/node_search_embedding_hyde.py`。

输入为共享状态中的改写问题与商品名称，兼容已有 `rewritten_question` / `confirmed_entities` 命名。主流程串联 `step_1_create_hyde_doc` 与 `step_2_search_embedding_hyde`；提示词位于 `app/query_process/agent/prompts/hyde.py`，没有覆盖已有意图确认入口。

输出 `hypothetical_answer`、`hyde_chunks`、`hyde_dense_vector`、`hyde_sparse_vector` 及 `retrieval_results.hyde_vector`。生成文本只作为检索输入，真实切片才进入证据列表；不覆盖原问题、普通查询向量、其它召回方向或最终答案。

主图现有 8 个节点、4 路召回。RRF 屏障等待问题向量、HyDE 和图谱三路结束，随后重排等待 RRF 和 Web。HyDE 业务异常返回本分支 failed 与空结果，其余分支仍可继续。

## 离线验证

共 37 组通过：

- `tests/check_search_embedding_hyde.py`：8 组，覆盖提示词与参数、空/超长/截断/拒绝/工具调用/角色无效响应、合并文本编码、真实证据边界、别名及过滤、stub 与配置、失败隔离、共享状态/完整八节点图与日志脱敏。
- `tests/check_search_embedding.py`：10 组，确认提取共享函数后普通检索行为保持一致。
- `tests/check_query_registration.py`：3 组。
- `tests/check_query_graph.py`：8 组，两个完成顺序都验证 RRF 等待 HyDE。
- `tests/check_query_runner.py`：3 组，正常路线 16 条节点开始/完成进度，澄清路线跳过 6 个节点。
- `tests/check_node_confirmation_history.py`：5 组，确认历史调用与运行依赖仍正常。

## 真实模型与只读检索

执行 `.venv/Scripts/python.exe -X utf8 tests/check_search_embedding_hyde_live.py`。

使用现有 `.env` 文本模型、本地 BGE-M3 和已配置 Milvus 生效切片；先运行普通检索，再生成一次 HyDE 文档并检索。

实测结果：假设文档 261 字；普通检索 5 条、HyDE 检索 5 条；HyDE 节点耗时 2.015 秒（含文本生成和检索，BGE 已由前一次普通检索加载）。模型初始化 1 次、缓存复用 1 次。

逐个 PK 回查生效版本，并比对正文：HyDE 的 5 条证据全部来自真实生效记录。输入状态保持不变，原问题检索结果和向量未覆盖；本次没有写入、删除 Milvus 数据或把假设文档入库。

结果文件：`outputs/search_embedding_hyde_live/result.json`。
脱敏日志：`outputs/search_embedding_hyde_live/logs/workflow_20261104_233351_5da244b6.log`。

本次只是功能验收，不是检索质量评测；没有据此宣称 HyDE 比普通检索更准确。2.015 秒是单条短问题的实测耗时，不是性能保证。

## Web 与日志验证

已重启本任务拥有的 Web 服务，并通过真实 HTTP 验证 `/health`、`/query`、历史查询和清理：返回 8 个完成节点，包含 HyDE；本次随机测试会话已清理，既有会话未动。前端标签与进度数量已同步。

Web 仍显式运行 stub，页面流程验证不会调用真实模型；意图识别、RRF、重排及最终回答业务仍待后续实现。本次真实业务测试是单独节点执行，不能视作完整问答已完成。

日志包含开始、阶段、字符数、数量、耗时、失败类型与代码位置；长等待每 15 秒报告一次。日志和报告不保存问题、假设文档、正文、凭据、原始响应或完整状态。
