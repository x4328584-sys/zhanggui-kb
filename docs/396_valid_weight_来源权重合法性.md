# _valid_weight：来源权重合法性

实现：`app/query_process/agent/nodes/node_rrf.py`，由配置对象和 weighted_rrf 复用。

输入任意 value，返回布尔值。接受有限 Real 数值且满足 `0 <= value <= 1000000`，拒绝布尔值、非数值、负数、NaN、Infinity 和过大权重。

先检查类型和范围，再调用 `math.isfinite`，因此超大整数先被范围判断拒绝，不会因浮点转换产生溢出。

该函数只判断单个值；“至少一路正权重”由 RRFConfig 单独约束。通用 weighted_rrf 允许全零来源，此时返回空列表。权重不在这里转换或归一化。

函数无副作用、不独立打日志。合法/非法权重在 tests/check_rrf.py 验证，失败日志由配置读取或融合入口记录，日志不涉及文档内容。
