# configure_logging：日志配置

代码：`workflow_logging.py`。

输入：输出目录、日志级别（默认 INFO）、可选日志文件位置。输出：日志文件绝对路径。

默认创建 `outputs/logs/workflow_时间_随机编号.log`，按 UTF-8 保存，同时输出到终端。自定义文件采用追加写入，不覆盖旧日志。输出目录参数改变时，默认日志目录也随之改变。

只配置 `zhanggui` logger，不开启第三方 HTTP 库调试日志。重复配置关闭旧处理器，避免重复打印。请在执行工作流前配置一次，不在并发运行中重新配置。

验证：`python tests/check_logging.py` 覆盖默认文件、自定义文件、级别过滤及重复初始化。
