# build_answer_citations：实际上下文来源

实现：`app/query_process/agent/nodes/node_answer_output.py`。

## 输入与输出

输入标准化上下文文档，返回引用来源字典列表。字段只包括 evidence_id、file_title、source_type，以及存在时的source_url。

## 流程

按 evidence_id 去重，保持上下文顺序；不暴露正文、向量、完整元数据或未送入Prompt的候选。该列表代表提供给本次生成的证据来源，不意味着自动验证了模型每一句话的归因。

前置答案不重新调用此函数，不附加旧候选来源；仅保留状态中显式给出的合法引用。无证据答复返回空引用列表。

## 日志与验证

INFO记录来源数和耗时，不打印引用内容或URL。`tests/check_answer_output.py` 检查实际上下文范围、前置答案无旧引用和副本隔离；Web只公开白名单字段。
