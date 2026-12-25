# QueryService._events

位置：`app/query_process/api/query_service.py`。

输入：会话、任务、起始游标。

输出：ready 后按序推送缓冲及新事件。

流程：等待条件通知；15 秒无事件注释心跳；末尾 final 后退出。ready 不带 ID。

日志与验证：INFO 等待及耗时。验证晚订阅、断线续传和末尾游标仅握手。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
