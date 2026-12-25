# load_history / _read_timestamp / _public_record

实现：`kb/history.py`。

输入：session_id，limit 默认为 50，必须为非 bool 的整数 1～200。

输出：最近 limit 条记录按时间从旧到新排列；标准 text 是字符串、ts 是 Unix 毫秒整数，_id 是真实 Mongo ID 字符串。兼容字段 content=text、created_at=UTC ISO 时间；同时保留 query_id 与稳定 id，便于页面恢复正在进行的同一轮。

流程：只查指定会话；有 ts 的规范记录按 ts/_id 倒序取最多 limit 条，无 ts 的旧记录按 created_at/_id 倒序取最多 limit 条。客户端统一时间后合并、去重、裁剪并正序返回，最多处理 2*limit 条候选。新结构优先读取 text/ts；旧 content/created_at 只在返回时转换，不写回。旧 created_at 支持 datetime 或 ISO 字符串；缺失或无法解释的旧时间以 0 排列在最早位置。

集合默认已改为 kb002；**不会自动跨集合读取或迁移旧 chat_history，不删除旧索引或旧记录**。如显式选择旧集合，读取兼容仍生效；混用复杂旧时间格式时应单独规划迁移，不在查询中批量改写数据库。

日志：INFO 输出会话与返回条数，不输出正文。验证新旧混读、按 ts 正序、limit、会话隔离、数字时间、ISO 兼容别名和无写操作，见 `tests/check_history_tools.py`。
