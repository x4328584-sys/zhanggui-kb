# QueryService.submit：新回合恢复确认状态

位置：`app/query_process/api/query_service.py`。输入为 QueryRequest，输出任务接收信息；真实执行使用服务端创建的新 WorkflowState。

先预留会话防止同会话查询/清空交叉，读取最近对话文本，再在 live 模式加载最新成功助手的确认快照。快照恢复成功后才保存本轮用户消息。恢复或读取失败返回 503，并释放预留，不启动后台任务。

每轮生成新的 task_id/query_id，继续使用原 session_id。仅把原始问题、最近历史、执行模式和确认快照放进新状态。旧答案、检索结果、图片、节点进度不会恢复，避免上一轮答案短路本轮检索。stub 不加载快照，保持旧联调行为。

INFO 记录接收、历史数量、任务和会话标识；异常仅记录类型与位置。验证：`tests/check_dialogue_persistence.py` 用同一离线存储重建服务，检查跨重启恢复、独立轮次、损坏快照在用户写入之前拒绝及清空重置。
