# QueryRequest / strip_query / SessionId

实现位置：`app/query_process/api/query_service.py`。旧 kb/web/query_service.py 兼容导出同一个请求模型。

输入：`query: str` 必填，`session_id: str | None = None` 可选，`is_stream: bool = False` 默认非流式。三个字段分别标注“查询内容”“会话ID”“是否流式返回”，接口文档可直接查看。兼容旧 JSON 入参 question/stream；实例属性与序列化输出使用 query/session_id/is_stream。

输出：校验后的请求对象；无效 HTTP 输入返回422。只传 query 时 POST /query 等待完整结果并返回200；显式 is_stream=true 时立即202，随后订阅SSE。

流程：严格字符串问题去空白后1～4000字符；会话ID为1～128个字母、数字、下划线或连字符，支持000015_hybrid及既有UUID，保留大小写；未提供或null时自动生成UUID。流式标记只接受布尔值，不将字符串false或整数误解释成开关。拒绝重复同义字段及额外字段。

`SessionId` 将同一会话规则用于 GET /stream 和 GET/DELETE /history，保证提交可用的会话也能订阅、读取及清空。每轮query_id仍由服务器生成UUID，与会话ID分开。会话标识不代表用户鉴权。

日志与验证：字段校验不打印正文；已有任务日志记录是否流式。验证缺少query、默认False、OpenAPI描述、可选会话、普通会话贯穿查询/SSE/历史/清空、旧字段兼容、长度类型与额外字段。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。

2026-11-04 本次验证：Web10组、历史13组通过；前端会话规则与默认关闭开关同步且JS检查通过。22:38重启本地服务后，实际OpenAPI显示三个规范字段、仅query必填、is_stream默认False；使用随机普通字符串会话，省略is_stream提交返回200，并经远程Mongo完成历史读取与定向清理。
