# node_hyde_vector：假设答案查询骨架

位置：kb/query_process/nodes.py。当前阶段仅创建节点骨架，不串联主图、不实现复杂业务。

输入：改写问题或原问题，以及可选检索计划。

输出：hyde_vector 方向的 skipped 空结果。 同时通过 stub_update 返回本节点的执行轨迹；不原地修改输入状态。

流程：不使用空假设答案发起查询；分支 query 暂记改写/原问题作为计划占位，error_code 表明未执行。

日志：方向、状态、数量与生命周期。 使用 @log_step 统一记录进入、退出、耗时和异常类型/代码位置。 不记录密钥、完整状态、历史对话、问题、摘要或切片正文。

验证：项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_query_stubs.py`。直接独立调用骨架，检查局部更新、输入隔离、占位状态及脱敏日志；不构建查询图，不请求真实服务。

