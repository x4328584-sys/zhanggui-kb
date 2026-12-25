# EntityReference：主体候选与确认

输入/输出：entity_id 为来源系统的实体标识，name 为主体名，source 为 history / llm / milvus / knowledge_graph / user；aliases 和 score 可选。

用于 WorkflowState.entity_candidates 和 confirmed_entities。来源不同的标识不得默认相等；实体对齐由后续节点执行，确定主体后再写 confirmed_entities。多主体使用列表表达；未明确时通过 intent_status=needs_clarification 返回澄清问题。

不覆盖导入流程的 item_name，不在此结构储存模型客户端或认证信息。score 保留来源评分，不把未校准分数当作跨来源置信度。

日志仅记录候选数量、确认数量和耗时，不输出实体原文或完整状态。类型声明本身没有副作用。

验证：tests/check_retrieval_flow_state.py 检查已确认主体可跨并行阶段保留，澄清分支不触发召回。实体识别、对齐和多轮追问算法尚未实现。
