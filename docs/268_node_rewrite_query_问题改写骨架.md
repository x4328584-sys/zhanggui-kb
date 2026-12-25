# node_rewrite_query：问题改写骨架

位置：kb/query_process/nodes.py。当前阶段仅创建节点骨架，不串联主图、不实现复杂业务。

输入：original_question，必须存在。

输出：rewritten_question 原样等于 original_question。 同时通过 stub_update 返回本节点的执行轨迹；不原地修改输入状态。

流程：只透传原问题，不调用大模型、不覆盖原问题；缺少必需输入时抛出 KeyError。

日志：生命周期与失败类型/位置，不输出问题。 使用 @log_step 统一记录进入、退出、耗时和异常类型/代码位置。 不记录密钥、完整状态、历史对话、问题、摘要或切片正文。

验证：项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_query_stubs.py`。直接独立调用骨架，检查局部更新、输入隔离、占位状态及脱敏日志；不构建查询图，不请求真实服务。

