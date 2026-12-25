# build_query_final：确认快照私有聚合

位置：`kb/web/query_runner.py`。输入为主图最终状态，输出为待服务层校验、存档和交付的结果字典。

保持答案、引用、图片和已完成节点的现有聚合。成功或追问结果包含 dialogue_state 时先校验，随后写入私有 `_history.dialogue_state`，与 rewritten_query/item_names 一起交给服务存档。完整快照不作为顶层公开字段。

可选 dialogue_summary 交给独立白名单规范化函数，只保留意图、动作、待补字段和澄清次数。失败或骨架结果不提交快照。服务仍在存档前做最终事件容量预检。

INFO 记录结果状态、图片和引用数量；快照校验记录结构数量而不输出内容。验证：`tests/check_dialogue_persistence.py` 检查私有聚合和公开摘要，`tests/check_query_runner.py` 检查主图事件、澄清短路与完整结果。
