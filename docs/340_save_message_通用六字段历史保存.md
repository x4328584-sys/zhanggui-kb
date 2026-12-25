# save_message / _save_message

实现：`kb/history.py`，类 `MongoHistoryStore`。

## 输入

`await store.save_message(session_id, role, text, *, query_id=None, rewritten_query='', item_names=None, ts=None)`。

session_id 为 1～128 字符非空标识；role 为 user/assistant/system；text 为非空字符串；rewritten_query 为字符串；item_names 为字符串列表；ts 为非负 Unix 毫秒整数。query_id 缺省时生成 UUID；ts 缺省时取当前毫秒时间。显式传入 query_id 用于重试幂等。

## 输出与原始 Mongo 文档

返回真实 Mongo `_id` 的字符串。新消息原始文档具有六个业务字段：

```json
{"session_id":"demo-session","role":"user","text":"网关如何接线？","rewritten_query":"这款网关的接线步骤是什么？","item_names":["示例网关"],"ts":1730000000000}
```

数据库额外保留 `_id/query_id` 用于标识与幂等；助手记录还可带 citations/images/status。**新写入正文直接为 text，时间直接为整数 ts；content/created_at 仅为读取兼容别名，不作为新消息主存储字段。**

## 流程

先完整校验输入，再通过唯一 `(session_id,query_id,role)` 执行 `find_one_and_update` 并返回更新后的真实 ID。text/rewritten_query/item_names 可更新；ts 只写 `$setOnInsert`，同轮重试不改变第一次时间。未提供 query_id 的两次独立调用是两条消息。

所有消息写入入口共用 `_save_message`；它支持仅首次写入与保留原正文两个内部策略。助手内容与展示字段在同一次 upsert 写入，不拆成先正文、后状态。

## 日志与验证

日志仅记录会话、轮次、角色、开始/结束和安全失败位置，不输出文本或数据库 URI。`tests/check_history_tools.py` 验证原始六字段、返回 ID、同轮更新且 ts 不变、无 query_id 独立保存、输入校验和未配置安全失败。测试使用显式假 URI/mock Mongo，不连接真实环境。
