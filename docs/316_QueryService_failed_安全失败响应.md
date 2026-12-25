# QueryService._failed / _log_failure

位置：`app/query_process/api/query_service.py`。

输入：固定错误码、固定安全提示或异常与操作名。

输出：无底层异常正文的失败结果和安全日志。

流程：统一 answer/citations/images/status/mode；日志提取异常类型和代码文件位置，禁止记录 str(error)。

日志与验证：ERROR 安全位置。测试异常含模拟秘密时日志和 HTTP/SSE 均不泄漏。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
