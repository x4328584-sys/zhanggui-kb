# recall_stub：召回占位结果

位置：kb/query_process/nodes.py。当前阶段仅创建节点骨架，不串联主图、不实现复杂业务。

输入：检索状态与 direction；要求有 rewritten_question 或 original_question。

输出：仅包含当前 direction 的 retrieval_results，chunks 为空，status 为 skipped。 

流程：计划禁用该方向时返回 DIRECTION_DISABLED，否则返回 STUB_NOT_IMPLEMENTED；没有计划时将当前方向视为待实现。query 保存改写问题或原问题以满足已有分支结构，不表示已执行查询。

日志：INFO 方向、启用标记、状态、结果数量，不输出 query。  不记录密钥、完整状态、历史对话、问题、摘要或切片正文。

验证：项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_query_stubs.py`。直接独立调用骨架，检查局部更新、输入隔离、占位状态及脱敏日志；不构建查询图，不请求真实服务。

