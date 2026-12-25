# _retrieve：形成标准商品检索输入

输入为本轮快照、任务ID、意图和已确认的问题。输出为 clear 状态、完整改写问题、标准 item_names、confirmed_entities 和检索计划。

标准商品名未出现在问题中时，以“关于标准名称：问题”补充检索文本，原始问题字段保持不变。保留已确认主体供后续指代使用，清除pending；通用新话题可无商品过滤。后续检索或生成失败时，尚未提交的快照不会覆盖Mongo中的上一轮快照。

复用现有问题向量、HyDE和联网搜索，图谱暂不启用。INFO由结果函数记录分支和数量。验证：`tests/check_intent_flow.py`、真实主图脚本 `tests/check_query_intent_live.py`。
