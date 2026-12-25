# node_generate_hypothetical：假设答案生成骨架

位置：kb/query_process/nodes.py。当前阶段仅创建节点骨架，不串联主图、不实现复杂业务。

输入：WorkflowState，暂不读取业务字段。

输出：hypothetical_answer 为空字符串。 同时通过 stub_update 返回本节点的执行轨迹；不原地修改输入状态。

流程：不生成虚构假设；真实 HyDE 提示词和模型调用留待后续节点实现。

日志：仅节点生命周期与 stub 标记。 使用 @log_step 统一记录进入、退出、耗时和异常类型/代码位置。 不记录密钥、完整状态、历史对话、问题、摘要或切片正文。

验证：项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_query_stubs.py`。直接独立调用骨架，检查局部更新、输入隔离、占位状态及脱敏日志；不构建查询图，不请求真实服务。

