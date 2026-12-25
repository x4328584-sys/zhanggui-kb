# _Subscription / _SubscriptionResponse

位置：`app/query_process/api/query_service.py`。

输入：预留配额的迭代器与 ASGI 调用。

输出：恰好一次配额释放。

流程：aclose 先同步归还再关闭生成器；整个响应 finally 保证头失败、正文失败、取消、未读首帧时也回收。

日志与验证：INFO 剩余连接数。验证反复未启动关闭、重复关闭和正常 Last-ID 回放。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
