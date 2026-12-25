# QueryService._prepare_final：隐藏完整确认状态

位置：`app/query_process/api/query_service.py`。输入为 runner 结果，输出已规范化、可安全发布的 final。

深复制后移除 `_history` 和任何误置顶层的 dialogue_state，再对白名单 dialogue_summary 做严格校验。执行模式由 QueryService 自身覆盖，不信任 runner 返回的 mode。随后沿用答案类型、图片、引用及事件容量检查。错误或超容量会产生失败结果，不保存成功助手快照。

SSE ready 与提交响应也使用同一服务端模式。仍只发布一个 final；节点早期 final 不得覆盖 runner 的完整聚合结果或私有历史数据。

日志记录任务、事件状态和容量分支，不记录完整结果。验证：`tests/check_dialogue_persistence.py` 检查公开结果不含快照，`tests/check_answer_transport.py` 和 `tests/check_query_sse_transport.py` 检查唯一终态、持久化顺序及实际本机流式传输。
