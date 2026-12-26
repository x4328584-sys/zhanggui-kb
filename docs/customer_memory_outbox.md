# 客户记忆的可靠投递

## 输入和归档边界

服务端在 complete_turn 的 metadata.memory 中提供已验证的 scope、是否执行 extract、是否为 control 回执和引用的文档 ID 列表 refs。未提供 memory 时保留原行为。原始用户消息仍然由 append_user 单独保存，正文留在历史集合中。助手回复和 memory_outbox 在同一次 MongoDB 文档写入中保存，_commit_final 成功后才发布 SSE final。队列只传标识，不复制聊天正文。

## 投递与恢复

1. history.save_answer 使用 $setOnInsert 写入提取标记。同轮回复重试不会覆盖已确认的标记。
2. Queue.dispatch 从历史和记忆文档读取待投递标记，按作用域、操作、目标和版本建立可重复投递的任务。任务写入后，按标记 ID 确认。旧标记的回执不会清除新操作。
3. Queue.claim 单次原子领取一条任务，写入租约和随机凭证。工作进程退出后租约可过期重领。Queue.finish 只接受当前凭证，超时重放要求消费者幂等。连续失败 8 次转入 failed，按作用域重试。
4. 在途保留操作结束后，如查到原记忆已停用，Queue.compensate 以新事件 ID 补发删除。任务重放不能恢复已遗忘的记录。

## 后台执行与回执

[Worker.run_job](../app/customer_memory/worker.py) 接收一条已领取的任务。处理时限仍为 140 秒，租约仍为 180 秒。开始时记录操作和尝试次数，处理和写入回执期间每 20 秒报告当前阶段和累计耗时。退出时清除进度定时器。正常收到数据库结果时返回真，回执异常时返回假，主循环沿用恢复等待。

处理期间取消不写回执，任务可在租约过期后重领。写回期间取消只停止等待，数据库线程仍可能完成。两种取消都原样向上传播。回执异常只记录状态待核、操作、耗时和异常类型及位置，不推断任务最终失败。

[Queue.finish](../app/customer_memory/queue.py) 接收任务、可选异常和处理耗时，返回匹配记录数。只有当前租约成功写入状态后才记录对应结果。成功记完成，第 1 至 7 次失败记 WARNING 并等待重试，第 8 次起记 ERROR 并转入 `failed`。过期回执只提示忽略。失败日志限于操作类别、尝试次数、状态、耗时、异常类型和代码位置，不写任务标识、凭证、客户内容或异常正文。

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_office_memory.py`。内存替身验证第 1、7、8 次失败、过期回执、定时提示、回执异常、两阶段取消和退出清理。真实数据库的租约竞争需另测。

## 验证和日志

同一客户同范围的预算使用新文档替换旧文档。已有预算文档缺少 slot 时由原句临时推导，保留原有版本凭证。多条匹配时前台请求选择，后台不盲目覆盖。范围、校验、日志和真实测试见[办公需求与预算](客户办公需求与预算.md)。

使用本机隔离 MongoDB 端口 27189，执行 `.venv\Scripts\python.exe -m tests.check_memory_outbox`，或在项目根目录设置 PYTHONPATH 后直接运行 tests/check_memory_outbox.py。测试只使用随机命名的 zg_test_ 数据库，结束后清理自己创建的库。覆盖同轮重试、投递中断、10 个竞争领取者、租约过期及过时回执。
