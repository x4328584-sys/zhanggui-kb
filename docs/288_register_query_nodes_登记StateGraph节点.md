# register_query_nodes：登记StateGraph节点

位置：kb/query_process/registry.py。

输入：StateGraph(WorkflowState)，使用别名 RetrievalGraphState 创建的图也可。

输出：登记完节点的原builder对象。

流程：先校验状态类型与全量节点重名，再调用 add_node 注册8项，包含同步 HyDE 扩展检索节点；不加边、不写路由、不编译、不invoke。重复登记明确拒绝且不新增部分节点。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py`，覆盖真实 StateGraph 的登记、重名检查、无边/路由、独立函数调用、输入不变、同步与异步日志及内容脱敏。此测试不编译主图、不调用外部服务。旧骨架兼容检查使用 tests/check_query_stubs.py。

