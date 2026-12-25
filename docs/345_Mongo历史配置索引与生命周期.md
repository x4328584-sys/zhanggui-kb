# MongoHistoryStore 配置、索引与关闭

公共实现位于 `kb/history.py`；旧 `kb/web/query_history.py` 仅 re-export `MongoHistoryStore/HistoryUnavailable`，导入新旧路径得到同一个类，不额外创建全局客户端。

构造参数：`MongoHistoryStore(uri=None, database=None, collection=None, *, timeout_ms=3000)`。uri 为 None 时显式读取项目根 `.env`，override=False，保留已有环境变量；显式 uri（包括空字符串）不读取 .env，便于离线注入。环境参数为 MONGODB_URI、MONGODB_DATABASE（默认 zhanggui）、MONGODB_COLLECTION（默认 kb002）。构造不连接，configured 只报告 URI 是否存在；不配置时业务操作报 HistoryUnavailable。

首次数据库操作才在工作线程建立客户端与索引：

- `history_session_turn_role_v2`：session_id/query_id/role 唯一索引，partialFilterExpression 只纳入 query_id 为字符串的记录；手工六字段消息没有 query_id，不会因缺失值互相冲突。
- `history_session_ts_v2`：session_id/ts 排序索引。

新索引使用独立名称，不修改或删除旧索引。旧集合若存在更严格的非 partial 唯一索引，它仍可能限制手工记录；需要单独评估迁移，不由工具擅自删除。默认改用 kb002 不代表已迁移 chat_history。

`_run_blocking` 将同步 PyMongo 放在线程池，客户端选择/连接/socket 和总体操作默认限时 3 秒。外层取消时 shield 等待底层线程真正结束再抛取消，避免归还会话预留后出现迟到写入。close 设置永久 closed 标记，使用同一连接锁等待首次建连结束并关闭；关闭后 _get_collection 拒绝重新开启。

日志仅类型、位置、阶段和耗时，无 URI/密码/正文。离线测试必须显式 fake URI/mock Mongo 或 uri=''，不可运行未隔离测试读取真实 .env。验证懒连接、默认集合、索引、取消等待、关闭后不重连及旧导入兼容，见 `tests/check_history_tools.py`。
