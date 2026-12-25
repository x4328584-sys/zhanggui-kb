# MongoHistoryStore / configured / _get_collection / _run_blocking / close

位置：`kb/history.py`。

输入：MONGODB_URI、MONGODB_DATABASE 默认 zhanggui、MONGODB_COLLECTION 默认 kb002；可直接构造注入，默认 3000ms。

输出：懒连接客户端及有界异步操作。

流程：首次在线程池连接并创建唯一 session_id/query_id/role 索引及会话时间索引；pymongo.timeout 控制整体操作。shield 底层线程；取消时等线程结束再抛取消，保留外层会话预留至真实写入结束。关闭复用同机制；永久设置 closed 标记，_get_collection 在锁内检查后拒绝再次建连。首次建连线程与关闭使用相同锁，避免客户端迟到创建后泄漏。

日志与验证：INFO 连接就绪与取消收尾；URI 不入日志。验证配置缺失、mock Mongo 索引、线程取消和关闭竞态。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。


当前通用工具升级：真实新消息以 text/ts 六字段保存在 kb002，ts 为 Unix 毫秒整数；旧 Web 模块仅 re-export。准确字段与更新规则以 [340](340_save_message_通用六字段历史保存.md)、[341](341_update_user_context_节点历史回填.md)、[342](342_load_history_毫秒时间与旧结构兼容.md)、[343](343_append_user_complete_turn_统一历史协议.md)、[345](345_Mongo历史配置索引与生命周期.md) 为准。旧 content/created_at 仅为读取兼容，不迁移旧集合。
