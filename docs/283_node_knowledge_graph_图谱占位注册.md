# node_knowledge_graph：图谱占位注册

更新：用户现已指定 `node_query_kg.py`，正式注册名改为 `node_query_kg`，见 [新图谱入口](292_node_query_kg_图谱查询节点骨架.md)。本页所述旧模块仅保留兼容，不再加入正式注册表；下文为此前实现记录。

位置：kb/query_process/node_knowledge_graph.py。

输入：改写问题或原问题、可选检索计划。

输出：retrieval_results.knowledge_graph 的 skipped 空结果。

流程：图谱暂无用户指定文件名，使用现有方向名称创建同名占位文件并登记，按要求最后实现。不做实体对齐或图数据库请求。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py`，覆盖真实 StateGraph 的登记、重名检查、无边/路由、独立函数调用、输入不变、同步与异步日志及内容脱敏。此测试不编译主图、不调用外部服务。旧骨架兼容检查使用 tests/check_query_stubs.py。

