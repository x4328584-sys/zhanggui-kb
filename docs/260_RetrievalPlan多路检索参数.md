# RetrievalPlan：单次请求检索计划

最新指定节点职责中，商品范围向量召回目标为Top5，RRF为Top10，重排最多10条。此前参数示例只是初版状态设计，不是已运行的默认配置；实际入口尚未实现。Web结果在Rerank阶段与RRF本地结果合并，登记说明见290号文档。

输入：未来入口提供的检索参数；输出：保存在 WorkflowState.retrieval_plan 中的纯数据，供节点读取，不含密钥或连接。

- enabled_directions：question_vector / hyde_vector / web_search / knowledge_graph 的启用列表。
- branch_top_k：每路召回数量；图示可取 10。
- rrf_k：RRF 排名平滑常数，与返回数量无关；示例取 60。
- rrf_top_k：融合后供重排的候选数量；按图示取 10。
- rerank_max_top_k：重排后最多保留数量，应不超过候选数量；图示动态选择的上限。
- rerank_min_score：可选最低相关性分数，需要按所用重排模型校准。
- rerank_score_drop：可选相邻排序分数的断崖差值，非通用概率；未设置时不启用断崖规则。
- max_clarification_rounds：澄清轮次上限，避免无限多轮追问。
- context_max_chars：回答上下文的字符预算；未来回答节点还需按实际模型 token 上限校验。

示例：

```python
plan = {
    "enabled_directions": ["question_vector", "hyde_vector"],
    "branch_top_k": 10,
    "rrf_k": 60,
    "rrf_top_k": 10,
    "rerank_max_top_k": 5,
    "max_clarification_rounds": 2,
    "context_max_chars": 6000,
}
```

示例不是自动注入的默认值。当前仅定义结构；未来入口需校验类型、正数范围、TopK关系、分支去重和服务配置。阈值过滤后允许零条证据，不强制凑足TopK；零证据应进入 insufficient_evidence，不能用假设答案填充。

日志只记录启用方向数量、参数合法性和耗时，不记录查询文本。验证：tests/check_retrieval_flow_state.py 验证参数在状态中保留，以及未启用方向能通过测试桩返回 skipped；真实调度和阈值逻辑后续实现。
