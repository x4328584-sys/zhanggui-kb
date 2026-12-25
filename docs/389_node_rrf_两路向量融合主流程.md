# node_rrf：两路向量融合主流程

主实现：`app/query_process/agent/nodes/node_rrf.py`；主图继续从兼容文件 `kb/query_process/node_rrf.py` 导入。

## 输入与输出

输入为共享 `WorkflowState`，读取两路实际向量召回结果、检索计划和显式执行模式。输出为局部更新：

```python
{
    "rrf_chunks": [{"chunk_id": "...", "rrf_score": 0.03, ...}],
    "retrieved_chunks": [{"chunk_id": "...", "rrf_score": 0.03, ...}],
    "query_node_trace": ["node_rrf"],
}
```

`rrf_chunks` 是业务输出名；`retrieved_chunks` 保持现有重排节点合同。两者内容相同但分别深复制，修改其中一个不会影响另一个或输入状态。

完整证据保留正文、商品名、文件名、Milvus pk、集合与引用标识；新增 `rrf_score`。保留原始 `score` 作溯源，实际后续应按 rrf_score 理解融合排名。`source_ranks`、`source_scores`、`retrieval_directions` 记录本次参与贡献的来源。

## 执行步骤

1. `extract_rrf_sources` 获取普通向量与 HyDE 分支，排除失败、跳过、禁用及残留列表。
2. 显式 stub 模式返回两个空结果列表与节点轨迹；不读取真实业务配置或执行融合。
3. `load_rrf_config` 加载 k、TopK 和来源权重。
4. 标准化两路命中，记录当前来源名次与原始分数；0 权重来源不参与。
5. `weighted_rrf` 按来源权重与名次累加、去重并截取 TopK。
6. 给输出文档添加 rrf_score，返回两份独立结果列表。

无有效候选返回空列表，覆盖本次状态中的旧融合输出。格式、身份冲突或配置错误抛出 `ValueError`，由主图终止本轮并报告失败；不伪造检索成功。

## 当前范围

仅融合向量数据库的普通问题检索与 HyDE 检索。Web 仍由后续重排阶段接入；KG 节点目前是占位，此处不计分。节点不需要加载模型、联网搜索或读写数据库。Web 页面保持显式 stub，节点实现不等于完整问答已上线。

## 日志与验证

记录节点开始、来源选择、配置、标准化数量、各路计分与去重统计、输出字段、最终数量和耗时。异常仅记录类型和代码位置，不输出正文、完整状态、URL 或凭据。

```powershell
.\.venv\Scripts\python.exe -X utf8 tests/check_rrf.py
.\.venv\Scripts\python.exe -X utf8 tests/check_query_registration.py
.\.venv\Scripts\python.exe -X utf8 tests/check_query_graph.py
```

独立测试验证计算结果及状态隔离；注册与图测试验证兼容导入、八节点路由及下游调用次数。真实两路召回接入应另记录实际服务验收；stub 流程不作为检索质量证明。
