# extract_rrf_sources：提取有效向量分支

实现：`app/query_process/agent/nodes/node_rrf.py`。

## 输入与输出

输入共享 `WorkflowState`。输出固定包含 `question_vector` 与 `hyde_vector` 两个键的字典，值为本次参与融合的输入列表。函数仅选择来源，不修改或标准化列表；后续标准化阶段进行深复制。

优先读取 `retrieval_results[方向]` 的分支状态与 chunks；只有对应分支不存在时才读兼容列表：

| 方向 | 列表回退优先级 |
| --- | --- |
| question_vector | embedding_chunks |
| hyde_vector | hyde_embedding_chunks，然后 hyde_chunks |

新别名已存在但值为空时，不回退到旧字段。分支状态为 complete 且零命中时，也不会回退到可能残留的旧列表。

## 处理顺序

1. 检查检索结果和计划是字典，enabled_directions 是字符串列表。
2. 方向被计划禁用时返回空列表，不读取残留命中。
3. 分支存在时必须具有 complete / failed / skipped 状态。complete 读取 chunks；failed / skipped 始终视为空，不回退别名。
4. 分支不存在时按表中顺序选择首个已存在的字段；均不存在则为空。
5. 检查选出的结果是列表或元组。

Web、图谱与其他方向均不参与该函数选出的融合来源。假设性文档字符串不作为文档候选；HyDE 必须使用实际从向量库召回的切片。

## 日志与验证

每路记录方向、分支原因（disabled / complete / failed / skipped / alias / missing）和输入数；生命周期日志记录耗时和失败位置，不输出查询或切片内容。

`.venv/Scripts/python.exe -X utf8 tests/check_rrf.py` 检查分支优先、空结果覆盖、失败/跳过不复用旧结果、启用计划与别名顺序。整个调用不进行远程访问。
