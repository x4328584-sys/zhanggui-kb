# select_answer_documents：答案上下文选择

实现：`app/query_process/agent/nodes/node_answer_output.py`。

## 输入与输出

输入 WorkflowState，优先读取 reranked_docs；仅字段不存在时兼容 reranked_chunks，明确空列表不回退。输出独立文档列表，包含 text/content/title/file_title/evidence_id/source_type 及必要原元数据。

## 流程

按重排顺序选入最多十篇，正文默认总预算 24000 字符、单篇最多 8000 字符。retrieval_plan.context_max_chars 可缩小预算，不得超过全局上限。空正文跳过，非法结构拒绝。标题最多 512 字符；没有 evidence_id 时根据来源及标识生成上下文标识。只复制实际候选，不读取 HyDE 假设、未选中候选或完整上游状态。

截断作用于本次 Prompt 的副本，不改变原检索文档。图片和引用也以该副本为范围，因此正文预算外的图片不会被误附到回答中。

## 日志与验证

INFO 记录输入数量、实际文档数、正文字符数和耗时；WARNING 记录空正文跳过及截断数量。无正文、URL或状态日志。

`tests/check_answer_output.py` 检查新旧字段优先级、深拷贝、数量/字符预算和截断外图片隔离。
