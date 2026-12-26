# log_step：节点日志装饰器

代码：`workflow_logging.py`。

输入：同步函数；输出：带日志的包装函数。使用 functools.wraps 保留函数签名和说明，兼容现有 LangGraph 注册方式。

同步节点使用 `@log_step`，节点内部使用 logger 记录关键分支及进度。异步协程使用 [log_async_step](289_log_async_step_异步节点生命周期日志.md)。两者均不跟踪生成器的完整迭代生命周期。

开始、成功、异常与运行编号的实际实现见 `71_log_step_wrapped_执行生命周期.md`。
