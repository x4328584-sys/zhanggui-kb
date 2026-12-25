# 六类查询接口与 MongoDB 最终验收

日期：2026-11-04。已按8.2.2实现 `/chat.html`、`POST /query`、`GET /stream/{session_id}`、`GET/DELETE /history/{session_id}`、`GET /health`；兼容旧页面 `/query.html` 与旧请求字段。

## 运行状态

MongoDB在Linux服务器1.13.161.254的Docker中运行，端口27017。用户云终端确认容器healthy、应用认证读写成功、匿名查询被拒绝。项目端真实连接检查通过，.env已启用远程参数。Windows本机仅安装Python客户端驱动，没有安装MongoDB数据库服务。

本地Web已重启读取新配置，页面 `http://127.0.0.1:8000/chat.html`，当前服务日志 `.local/query_web_20261104_215340.stderr.log`。进程记录 `.local/query_web.pid`，只用于本次管理，后续操作须重新核对命令、路径与监听端口。

## 自动验证

| 检查 | 结果 |
| --- | --- |
| check_query_runner.py | 3组通过：真实图进度、澄清短路、增量与历史元数据适配 |
| check_query_web_service.py | 10组通过：请求、SSE、会话、失败、缓冲与回收 |
| check_query_history.py | 12组通过：历史协议、持久失败、并发、幂等、终态一致、关闭 |
| check_web_service.py | 5组通过：原文件导入服务回归 |
| check_query_sse_transport.py | 1组通过：本机真实TCP及时增量、唯一终态与关闭 |

以上31组不调用真实模型，历史测试显式注入替身。另 `check_query_history_remote.py` 一组真实远程MongoDB测试通过：提交生成用户/助手记录，真实ObjectId与改写/主体字段正确，创建新应用后可恢复，limit有效，DELETE仅清除独立测试会话。测试回答明确标记为接口验证文本，并非模型生成。

## 浏览器验证

新版页面真实提交流式问题，SSE展示7节点100%；刷新后从MongoDB读取历史问题；关闭流式后提交，POST完成后直接展示结果；恢复流式开关。浏览器脚本错误记录为空。清空的实际数据库验证使用独立测试会话，未清除用户现有会话。

## 边界与修复

终态在写入MongoDB前校验格式与完整SSE容量；超大或格式错误的答案不会作为成功助手消息入库。完成存档与终态发布延迟响应取消，避免服务关闭时“历史成功但网页失败”。关闭等待在途数据库操作，关闭后拒绝重开客户端。

查询业务目前仍为已连接的LangGraph骨架；普通运行的answer为空且status=stub。真实商品确认、混合检索、联网查询、RRF、重排、LLM回答仍需后续实现。此次没有把占位提示存成助手答案。

历史使用MongoDB持久化，活动任务和SSE缓冲仍为单worker内存；重启后已保存历史保留，进行中的任务不能自动续跑。健康接口只表示Web存活。

日志不包含密码、URI、正文或模型响应。详细协议见299，远程记录见334，故障回归见339。
