# extract_rerank_query：提取评分问题

实现：`app/query_process/agent/nodes/node_rerank.py`。

## 输入与输出

输入为 `WorkflowState`，输出去除首尾空白的问题字符串。

## 流程

按 `rewritten_query`、`rewritten_question`、`original_query`、`original_question` 的顺序，读取第一个实际存在的字段。前者明确为空时拒绝处理，不回退到可能过时的后者。要求非空字符串，原始长度不超过 16000 字符，否则抛出 ValueError。

## 日志及验证

记录开始、有效字符数、耗时和失败类型/位置，不记录问题内容。`tests/check_rerank.py` 检查字段优先级、旧字段兼容、显式空值、非法类型和超长输入。
