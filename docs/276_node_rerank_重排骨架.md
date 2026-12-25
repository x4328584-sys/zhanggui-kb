# node_rerank：重排骨架

位置：kb/query_process/nodes.py。当前阶段仅创建节点骨架，不串联主图、不实现复杂业务。

输入：retrieved_chunks，可省略。

输出：reranked_chunks 为空列表。 同时通过 stub_update 返回本节点的执行轨迹；不原地修改输入状态。

流程：不加载重排模型、不计算分数或动态TopK。

日志：记录输入候选数量及输出0条。 使用 @log_step 统一记录进入、退出、耗时和异常类型/代码位置。 不记录密钥、完整状态、历史对话、问题、摘要或切片正文。

验证：项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_query_stubs.py`。直接独立调用骨架，检查局部更新、输入隔离、占位状态及脱敏日志；不构建查询图，不请求真实服务。

