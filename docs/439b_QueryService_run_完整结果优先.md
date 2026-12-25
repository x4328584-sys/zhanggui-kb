# QueryService._run：完整结果优先

输入一轮状态与任务管理对象；输出通过既有终态发布机制交付。runner 返回字典时以完整返回值为准，保留 `_history`、done_list 和最终答案。仅当旧 runner 不返回字典时才兼容其 pending_final。

此规则避免节点 early final 抢先覆盖图聚合结果。随后仍严格按预检、归档、发布执行。日志沿用后台任务生命周期，不输出结果。验证：`tests/check_answer_transport.py` 同时发送 early final 与完整返回，确认最终答案和改写/主体均来自完整返回。
