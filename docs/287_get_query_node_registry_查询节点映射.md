# get_query_node_registry：查询节点映射

位置：kb/query_process/registry.py。

输入：无。

每次调用返回独立的十项节点映射。

主图中八个异步入口分别负责意图、规划、子题执行、HyDE、图谱占位、Web、RRF 和回答。原问检索和重排保留同步工作线程。图谱占位只构造局部状态，接入外部 I/O 时需改用异步驱动。同步 HyDE 兼容导出仍供独立脚本使用，注册表路由至异步实现。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py`，覆盖真实 StateGraph 的登记、重名检查、无边/路由、独立函数调用、输入不变、同步与异步日志及内容脱敏。此测试不编译主图、不调用外部服务。旧骨架兼容检查使用 tests/check_query_stubs.py。

