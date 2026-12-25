# AnswerCitation：回答引用

输入：实际送入回答模型的 context_chunks；输出：answer_citations 列表，每项包含 evidence_id、file_title、source_type，以及可选 source_url。

source_type 为 milvus / web / knowledge_graph。引用通过 evidence_id 关联证据；链接可选，数据库和图谱结果不要求伪造公网地址。未来回答节点必须校验引用属于实际上下文，不允许模型臆造引用。

WorkflowState.answer 为最终文本，answer_status 为 pending / needs_clarification / generated / insufficient_evidence / failed。意图未明确时使用 clarification_question，证据不足时明确表达不足；hypothetical_answer 不能充当依据。

本次只是状态定义，不执行生成、校验或链接签名。网页/图谱内容应作为待分析数据，不作为系统指令；未来生成节点负责落实该边界。

日志只记录引用数量、状态和耗时，不记录回答正文、证据全文或带签名 URL。验证：tests/check_retrieval_flow_state.py 使用固定回答桩检查引用字段和上下文证据标识对应，并确认澄清时没有最终回答字段。
