# QueryService.close

位置：`app/query_process/api/query_service.py`。

输入：无。

输出：停止接收，完成取消回收并关闭 Mongo 客户端。

流程：取消并等待后台任务与预留操作；尚未运行查询补 SERVICE_STOPPED；数据库线程取消等待到实际结束，避免晚写。

日志与验证：INFO 回收数。验证关闭时没有悬挂任务、预留和迟到写入。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
