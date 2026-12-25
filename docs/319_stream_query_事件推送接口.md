# stream_query

位置：`app/query_process/api/query_service.py`。

输入：会话 UUID、query_id、Last-Event-ID。

输出：SSE 响应。

流程：发送头前验证订阅；no-cache 与禁代理缓冲；响应 finally 幂等关闭订阅。

日志与验证：INFO 连接生命周期。验证 SSE 帧、业务 error 与 failed final、头/正文发送失败释放。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
