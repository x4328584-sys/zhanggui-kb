# QueryService._run / _commit_final

位置：`app/query_process/api/query_service.py`。

输入：独立状态、会话、任务记录。

输出：唯一终态和历史收尾。

流程：默认 runner 通过 QueryContext 向图注入本服务的历史工具，使确认节点在执行中保存用户元数据；自定义 runner 的既有签名保持不变。限时 await 图，剥离 _history，封闭后续 emit 并调用 _prepare_final 校验结果。_commit_final 的子任务先用实际可发布 payload 更新用户元数据和助手历史，再发布同一 payload。该提交区间 shield：外层取消等待子任务真实结束；已写成功则发布原成功，写失败才转安全失败。尚未进入提交区间的取消补 SERVICE_STOPPED；stub 不存助手提示。确认节点历史失败返回 HISTORY_UNAVAILABLE 并标记 history_persisted=false；这表示本轮未完整归档，提交时的原问题可能已保留。

日志与验证：INFO 开始/结束/耗时，ERROR 仅类型和位置。验证超大/错误类型结果不作为 completed 保存、落库先于 final、关闭发生于提交期时持久结果与最终事件一致、失败不泄漏、状态隔离。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
