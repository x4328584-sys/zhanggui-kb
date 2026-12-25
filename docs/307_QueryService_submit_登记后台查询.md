# QueryService.submit / _reserve / _release_reservation

位置：`app/query_process/api/query_service.py`。

输入：QueryRequest。

输出：202 接收信息或安全 409/503。

流程：先同步预留会话，再调用公共 MongoHistoryStore.load_history 读取最近20条历史，以 append_user 幂等保存当前原问题；历史 text 转换为共享 WorkflowState 中的 content，且不把当前提问重复放入先前历史。task_id 与入库 query_id 相同；后台 Task 运行，finally 释放预留。无 Mongo 只允许 stub 并标注 history_persisted=false，配置后故障不降级。

日志与验证：INFO 接收与历史条数。验证同会话提交/删除竞态、跨会话隔离、取消时预留释放。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
