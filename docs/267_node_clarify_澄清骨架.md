# node_clarify：澄清骨架

位置：kb/query_process/nodes.py。当前阶段仅创建节点骨架，不串联主图、不实现复杂业务。

输入：WorkflowState，暂不读取业务字段。

输出：clarification_question 为空字符串。 同时通过 stub_update 返回本节点的执行轨迹；不原地修改输入状态。

流程：不生成真实澄清问题，不增加轮次，不执行分支跳转或循环；后续再实现。

日志：仅节点生命周期与 stub 标记。 使用 @log_step 统一记录进入、退出、耗时和异常类型/代码位置。 不记录密钥、完整状态、历史对话、问题、摘要或切片正文。

验证：项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_query_stubs.py`。直接独立调用骨架，检查局部更新、输入隔离、占位状态及脱敏日志；不构建查询图，不请求真实服务。

