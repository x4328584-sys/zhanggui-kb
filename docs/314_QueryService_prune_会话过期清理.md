# QueryService._prune

位置：`app/query_process/api/query_service.py`。

输入：内存会话及单调时间。

输出：清理超过 TTL 的空闲会话。

流程：活跃查询、有订阅者、正在预留提交/清空均不驱逐；仅删除内存，不删 Mongo 历史。

日志与验证：INFO 清理数量。验证过期 404、活动会话保留与数据库历史可恢复。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
