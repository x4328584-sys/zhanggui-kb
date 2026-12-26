# log_async_step：异步节点生命周期日志

位置：workflow_logging.py。

输入：异步函数；装饰后保留函数名称及协程性质。

输出：异步包装函数，await 后原样返回结果或抛出原异常。

真正执行 `await` 时记录开始并复用或创建运行编号。正常返回记录完成，普通异常只记录类型、位置和耗时。执行中收到 `asyncio.CancelledError` 时，只记一条 INFO 取消终态和耗时，原样向上传播，不记录取消原因。所有路径都在 `finally` 恢复日志上下文。尚未开始执行的协程没有节点日志。

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_logging.py`。测试等待节点进入后取消真实任务，核对唯一终态、运行编号、脱敏和取消传播。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py`，覆盖真实 StateGraph 的登记、重名检查、无边/路由、独立函数调用、输入不变、同步与异步日志及内容脱敏。此测试不编译主图、不调用外部服务。旧骨架兼容检查使用 tests/check_query_stubs.py。

