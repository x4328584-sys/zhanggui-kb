# RetrievalBranchResult：单个检索方向结果

按用户查询流程图，正式方向名称为 question_vector（问题向量）、hyde_vector（假设答案向量）、web_search（网络搜索）、knowledge_graph（实体对齐与图谱）。原 rewritten_sparse 等只是初版测试示例。分支状态结构和按方向替换的 reducer 保持兼容，不限制后续扩展方向。

输入/输出：query 为该路实际执行的查询，chunks 为 RetrievedChunk 列表，status 为 complete、failed 或 skipped；可选 elapsed_seconds 为耗时，error_code 为受控错误代码。

使用方式：retrieval_results 的键代表稳定的方向名称，每个分支只返回自己的键，例如：

```python
return {"retrieval_results": {
    "rewritten_sparse": {
        "query": state["rewritten_question"],
        "chunks": [],
        "status": "complete",
        "elapsed_seconds": 0.2,
    }
}}
```

complete + 空列表表示查询成功但零命中；failed + 空列表表示检索失败；skipped + 空列表表示未执行。失败或跳过时不能残留之前成功的切片。不要将异常原文、HTTP 响应、凭据放入 error_code；使用 RETRIEVAL_TIMEOUT 等固定代码。

日志：只记录计数、阶段、耗时或受控代码，不记录 query 或 chunks 正文。验证：tests/check_retrieval_state.py 检查真实并行图中各路查询与切片独立保存，失败和零命中明确区分。
