# QueryService._encode

位置：`app/query_process/api/query_service.py`。

输入：事件、字典、轮次和序号。

输出：标准 SSE 字符串。

流程：JSON 保留 Unicode，拒绝 NaN，换行正确转义，事件 ID 为 query_id:seq。

日志与验证：不打印 payload。验证中文、换行、emoji 与序号。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
