# 准备Milvus融合参数

对应：`_prepare_hybrid_search`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

reqs、两项权重、norm_score、limit、output_fields、search_params。

## 输出

复制的请求、WeightedRanker、最终数量、输出字段与 SDK 顶层参数。

## 流程

验证单条查询的 Dense/Sparse 固定顺序，权重各为有限 [0,1] 数且不同时为零；权重无需强制和为 1。norm_score 必须为 bool。默认返回 item_name；显式 [] 保留为空字段列表。search_params 只支持 ef、topk、consistency_level、offset、round_decimal、partition_names；ef 写入 Dense 请求 param.params，须不少于该路 limit，且不大于 32768，目标索引须支持 ef。topk 是最终 limit 的别名；limit 不等于默认 5 且与 topk 不同时拒绝。其他路索引参数应在构建请求时分别传入。请求和参数均深复制，防止原地修改。

## 日志

单路候选数小于最终数量时 WARNING；正常数量、权重及结果日志由外层输出。

## 验证

离线测试权重次序、norm_score=False、ef 仅进入 Dense、topk 转换、不支持参数拒绝、冲突拒绝、原请求保持不变。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

