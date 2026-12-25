# _validate_provenance：来源元数据校验

实现：`app/query_process/agent/nodes/node_rrf.py`，weighted_rrf 在处理非零权重来源的文档前调用。

输入为切片字典；无返回值，不修改文档。仅校验已存在的溯源字段，不要求独立 ID 文档必须包含正文或来源信息。

- source_ranks / source_scores 必须为字典，键为非空字符串。
- source_ranks 的值必须是正整数，拒绝布尔值。
- source_scores 的值必须为有限实数，拒绝布尔值、NaN 和 Infinity。
- retrieval_directions 必须为非空字符串组成的列表；空列表允许。

非法字段抛出 ValueError，避免合并时出现类型错误或输出无法解释的来源元数据。校验不尝试读取网络或修复上游正文。

无单独内容日志；weighted_rrf 记录失败类型与代码位置。tests/check_rrf.py 覆盖合法来源合并及非法容器/排名/分数/方向。
