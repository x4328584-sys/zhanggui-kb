# QueryService.__init__：服务端执行模式

位置：`app/query_process/api/query_service.py`。新增可选构造参数 `execution_mode`，只接受 `live` 或 `stub`。显式参数优先，否则读取 `QUERY_EXECUTION_MODE`，缺省为 `live`。

模式由服务器决定，QueryRequest 不开放客户端模式或完整状态字段。真实模式要求可用 MongoDB 配置，以便从持久化记录恢复意图确认状态；未配置时提交返回 503，不启动图。显式 stub 继续支持原骨架联调和无数据库场景。非法配置立即抛出 ValueError。

仍采用单 worker 的内存会话预留和串行限制；同一会话的在途查询或历史清空返回 409。该限制不是分布式锁，当前不支持多个 worker 或多实例同时写同一会话。

模式通过服务启动日志及接收结果/SSE ready/final 体现，不记录配置秘密。验证：`tests/check_dialogue_persistence.py` 检查默认 live、环境 stub、非法模式和无 Mongo 的 503；旧 API/SSE 离线测试显式传 stub。
