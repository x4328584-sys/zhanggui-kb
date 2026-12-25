# _title：选择重排文档标题

实现：`app/query_process/agent/nodes/node_rerank.py`。

## 输入与输出

输入为文档字典，输出去除首尾空白的标题字符串；无有效标题返回空字符串。

## 流程

依次检查 `file_title`、`title`、`item_name`，采用第一个非空字符串，不把 None、数字或其他对象强转为标题。不修改原文档。

## 日志及验证

这是纯字段选择函数，不独立打印文档信息；外层 `merge_documents` 记录开始、来源数量、过滤数量与耗时。`tests/check_rerank.py` 的本地和网络标准化用例检查标题优先级、空标题与原元数据保留。
