# stub_update：骨架局部更新

位置：kb/query_process/nodes.py。当前阶段仅创建节点骨架，不串联主图、不实现复杂业务。

输入：node_name 与本节点的局部更新字段。

输出：局部更新字典及只含当前节点名的 query_node_trace 列表。 

流程：记录 stub 标记并附加轨迹；不合并输入完整状态。未来并行节点由框架合并轨迹，同一轮兄弟节点顺序不作保证。

日志：INFO 节点名称与模式，不输出 updates 内容。  不记录密钥、完整状态、历史对话、问题、摘要或切片正文。

验证：项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_query_stubs.py`。直接独立调用骨架，检查局部更新、输入隔离、占位状态及脱敏日志；不构建查询图，不请求真实服务。

