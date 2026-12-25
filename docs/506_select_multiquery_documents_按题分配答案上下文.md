# 按子题分配答案上下文

对应函数：`select_multiquery_documents`，由 `select_answer_documents` 在多题模式调用。

## 输入与输出

- 输入：父级 `reranked_docs`、`query_plan`、`subquery_results` 和可选 `retrieval_plan.context_max_chars`。
- 每条父级文档必须带 `covered_subquery_ids`；`subquery_scores` 保存各题独立重排分数。
- 输出：最多十条标准化答案文档，保留关联子题、各题分数、真实证据标识与 `context_truncated`。

## 流程

1. 只读取 `status=complete` 子题明确关联的文档，不继承其他题或未关联的候选。
2. 将文档评分替换为该子题评分，复用 `select_generation_sources`；缺失该题分数时不能沿用别题高分触发本地独占。
3. 使用计划中的子题原问及商品范围判断来源，不把依赖摘录中的关键词当作用户联网意图。
4. 在有候选的各题之间均分正文字符预算，再复用单题选择器进行正文校验、来源规范化与裁剪。总预算最多 24000 字符，单文档最多 8000 字符。
5. 按题轮转合并，对相同证据去重并联合 `covered_subquery_ids` 和 `subquery_scores`。同一证据不同裁剪长度取较长正文；仍不超过分配总预算。
6. 无证据标识时，根据来源、集合及主键或 URL／正文摘要生成稳定标识，避免不同子题都回退成 `context:1` 后被错误合并。

网页按网址与裁剪前摘要区分。兼容缺少编号或不同摘要沿用同一旧编号的输入，先分配标识再裁剪。即使两段只剩相同前缀也分别保留归属和引用。某题预算为零时不继承其他题的编号。

单题的来源优先与字符预算规则保持原有行为。多题预算采取保守均分，不为追求填满总预算重新引入已过滤的来源。

## 日志与验证

INFO 记录子题数、有候选题数、去重文档数、正文字符数与预算；日志不记录正文、查询、网址或完整状态。外层装饰器记录耗时与错误类型／位置。

离线测试：`tests/check_multiquery_answer.py`，覆盖一题本地＋另一题网页、共享文档独立分数、预算公平、跨题去重、空关联和无标识文档等。

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_multiquery_answer.py`。使用合成候选，不评价真实模型回答质量。
