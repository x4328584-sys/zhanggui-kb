# RunContextFilter.filter：附加运行编号

代码：`workflow_logging.py`。

输入：标准 logging 的 LogRecord；输出：True，并补充 record.run_id。

从 ContextVar 读取当前运行编号，不读取共享业务状态。未处于带日志的执行入口时编号为 `-`。通过 run_initial_nodes 执行时，编号会随上下文传递给各节点，方便串联同一次执行。

验证：日志测试检查一次工作流的编号相同、下一次运行的编号不同。
