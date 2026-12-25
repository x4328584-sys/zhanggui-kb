# save_answer：原子提交答案与意图快照

位置：`kb/history.py`。在现有答案入库参数上增加可选 `dialogue_state`，输出仍为助手文档 ID。

保存前校验文本、引用、图片和意图快照。正文、元数据、图片、引用、成功状态与快照一起进入同一次 MongoDB `find_one_and_update`，沿用 `(session_id, query_id, role)` 唯一键和 upsert。不存在单独状态集合，因此不会发生答案已保存而另一份确认状态未保存的双写不一致。重复保存同一轮不会增加助手文档或改变首次 ts。

未传快照时写入空对象，后续恢复从空状态开始。公开历史和 LangChain 消息元数据不暴露完整快照。此保证是单个助手文档的原子性，不代表用户文档与助手文档跨文档事务。

日志记录生命周期、图片数、引用数；不输出快照。验证：`tests/check_dialogue_persistence.py` 检查同一个更新包含文本与快照、同轮幂等、公开历史隔离；`tests/check_answer_transport.py` 保留图片、引用和取消回归。
