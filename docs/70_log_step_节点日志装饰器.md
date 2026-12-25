# log_step：节点日志装饰器

代码：`workflow_logging.py`。

输入：同步函数；输出：带日志的包装函数。使用 functools.wraps 保留函数签名和说明，兼容现有 LangGraph 注册方式。

用法：在新节点函数上添加 `@log_step`，节点内部再使用 logger 记录关键分支及进度。仅适用于同步节点；后续若引入异步或生成器节点，需要先扩展对应包装方式。

开始、成功、异常与运行编号的实际实现见 `71_log_step_wrapped_执行生命周期.md`。
