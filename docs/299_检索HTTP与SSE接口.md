# 检索 HTTP 与 SSE 接口

路由实现在 `app/query_process/api/query_service.py`，由 FastAPI 主应用注入 QueryService；历史存储为 MongoHistoryStore。旧 kb/web/query_service.py 保留兼容导入。

| 路由 | 输入 | 输出/用途 |
| --- | --- | --- |
| GET /chat.html | 无 | 查询页面 |
| GET /query.html | 无 | 同一页面兼容地址 |
| POST /query | query、session_id、is_stream | 流式 202 或非流式完整结果 |
| GET /stream/{session_id} | query_id、Last-Event-ID 可选 | SSE 事件 |
| GET /history/{session_id} | limit 默认 50，范围 1～200 | MongoDB 最近历史（默认 kb002） |
| DELETE /history/{session_id} | 字符串会话 ID | 清空该会话历史 |
| GET /health | 无 | `{"ok":true}`，只表示进程存活 |

## POST /query

```json
{"query":"网关如何接线？","session_id":"81a05e45-14fb-4b94-bf6b-26a077b8c88e","is_stream":true}
```

session_id 可省略或传null，由服务端生成UUID；也可指定000015_hybrid等1～128个字母、数字、下划线或连字符。is_stream 默认 false，省略时等待结果。兼容旧字段 question/stream；不能同时重复提供新旧同义字段或提供客户端历史。问题为空、超过 4000 字符或类型不正确时返回 422。请求对象和OpenAPI字段统一为query/session_id/is_stream。

流式返回 202：session_id、query_id、status=accepted、message=`结果正在处理中...`、is_stream/stream、mode=stub、history_persisted。

非流式等待图与历史收尾完成后返回 200：answer、done_list、message=`处理完成！`、citations、images、status、mode、session_id、query_id、history_persisted。占位说明通过 stub_message 单独提供，不将联调提示伪装成答案。

冲突 409；Mongo 未配置时 stub 可运行但 history_persisted=false。已配置却不可用返回 503，执行失败 500，超时 504。失败正文不包含底层异常消息。

## SSE

提交后用返回的两个 ID 连接 `/stream/{session_id}?query_id={query_id}`。query_id 缺省取该会话最近任务；建议页面始终显式指定，避免多轮歧义。

响应类型 text/event-stream，Cache-Control:no-cache，X-Accel-Buffering:no。

- ready：握手，不带事件 id。
- progress：node/label/status/completed/total/percent/done_list/running_list，更新处理面板。
- delta：text 增量；非流式不发送。
- error：业务失败的固定 error/error_code/message，其中 error 与安全 message 相同；页面应区分带 JSON data 的业务 error 和 EventSource 连接错误。
- final：一次完整终态；失败时 error 后跟 failed final，页面收到 final 后关闭 EventSource。

除 ready 外每个事件带 query_id:seq。断线后使用 Last-Event-ID 回放，多个订阅独立读取。订阅超过 4 个返回 429；未知/过期或跨会话任务 404；游标非法、跨任务或超前 400。15 秒没有新事件输出注释心跳。

## MongoDB 历史

GET 返回 `session_id/items/history/history_persisted`；items 为规范列表，history 为兼容别名。每条包含 `_id`（真实 Mongo ObjectId 的字符串）、session_id、role、text、ts（Unix 毫秒整数）、rewritten_query、item_names，同时提供 id/query_id/content/created_at 便于旧客户端识别轮次。按时间正序返回最近 limit 条。

DELETE 只删除该 session_id，返回 message=`History cleared`、deleted_count、session_id、history_persisted=true。清空时存在本会话正在运行的查询或历史操作返回 409。未配置或不可用的 Mongo 返回 503，不使用内存缓存冒充数据库历史。

## 日志与验证

记录接收、条数、任务状态和耗时；不记录请求正文、历史文本、答案、数据库 URI 或原始错误。验证入口为 Web、history、SSE transport 三个测试脚本。当前任务缓冲只支持单 worker；历史有 Mongo 持久化，但活动任务与 SSE 缓冲重启后丢失。

## 刷新前探测流式任务

`probe_stream` 接受 `HEAD /stream/{session_id}?query_id=…`。必填 UUID，先复用 SSE 的会话授权，再由 `QueryService.can_replay` 清理过期缓存并核对当前会话下该任务是否为可回放的流式记录。可用返回 204，任务不存在或非流式返回 404，响应无正文且禁止缓存。不占用订阅配额，不为探测延长任务有效期。GET 订阅仍独立校验权限和游标。日志只记是否可回放。

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_query_web_service.py`，使用 TestClient 与替身验证授权拒绝、跨会话、缺少编号、非流式和重复探测。线上反向代理是否转发 HEAD 仍需部署时核对。
