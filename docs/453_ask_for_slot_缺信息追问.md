# ask_for_slot：缺信息追问

输入为本轮快照副本、任务ID、意图及待解决问题。输出为 needs_clarification、前置答案和新快照，当前请求直接进入答案节点并结束。

问题语义不清时追问具体问题；型号缺失时追问商品；多个对齐候选时展示有序选项。仅更新副本，累计最多3次追问，超过后清除pending并提示重新提问，不无限调用检索。多个未知商品无法映射单个补充名称时保留完整范围，要求补齐所有未知型号。

INFO记录动作、澄清次数和数量，不输出问题正文。验证：`tests/check_intent_flow.py`；Mongo跨服务恢复见 `tests/check_dialogue_persistence.py`。
