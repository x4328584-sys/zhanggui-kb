# QueryService.subscribe

位置：`app/query_process/api/query_service.py`。

输入：session_id、query_id 可选、Last-Event-ID 可选。

输出：预留配额的独立订阅迭代器。

流程：按会话定位任务，验证游标和 4 连接上限，再预留配额。前一轮仍保留，旧订阅不读取新任务。

日志与验证：INFO 回放起点与连接数。验证 404/400/429、多订阅与旧轮隔离。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
