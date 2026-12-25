# query_health

位置：`app/query_process/api/query_service.py`。

输入：GET /health。

输出：HTTP 200，{ok:true}。

流程：仅表明 Web 进程可响应，不探测 Mongo，不代表真实检索节点已实现。

日志与验证：不为每次探针增加业务日志。验证响应形状、无网络调用及其他路由不受影响。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
