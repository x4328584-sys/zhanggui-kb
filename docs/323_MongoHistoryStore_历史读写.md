# load_history / append_user / complete_turn / _public_record

位置：`kb/history.py`。

输入：会话 UUID、轮次 UUID、用户文本、改写/主体元数据和最终结果。

输出：按时间正序最近 N 条公开历史，或幂等写入完成。

流程：load 倒序截取后反转；用户 $setOnInsert，完成时更新 rewritten_query/item_names，再 upsert 实际 assistant；stub 不存提示。外部 _id 为真实 Mongo ObjectId 字符串，text/ts 为规范字段，content/created_at 为别名。多文档写入不承诺事务。

日志与验证：INFO 条数/角色/状态；不打印文本。验证跨服务恢复、唯一索引幂等、元数据与 ObjectId 转换。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。


当前通用工具升级：真实新消息以 text/ts 六字段保存在 kb002，ts 为 Unix 毫秒整数；旧 Web 模块仅 re-export。准确字段与更新规则以 [340](340_save_message_通用六字段历史保存.md)、[341](341_update_user_context_节点历史回填.md)、[342](342_load_history_毫秒时间与旧结构兼容.md)、[343](343_append_user_complete_turn_统一历史协议.md)、[345](345_Mongo历史配置索引与生命周期.md) 为准。旧 content/created_at 仅为读取兼容，不迁移旧集合。
