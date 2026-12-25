# route_after_confirmation：意图确认后的路线选择

位置：`kb/query_process/main_graph.py`。

输入：共享 `WorkflowState` 中的 `answer`、`intent_status`、`query_execution_mode`。返回节点名称或节点名称列表，不修改输入状态。

判断顺序：

1. 存在非空字符串 `answer`：直接进入 `node_answer_output`，保留前置回答。
2. `intent_status=needs_clarification`：直接进入 `node_answer_output` 透传澄清文本，本轮结束；下一轮由用户回复触发，不在图内自动循环。
3. `intent_status=clear`：启动问题向量、HyDE、图谱、联网四个召回节点。
4. `intent_status=pending` 且显式设置 `query_execution_mode=stub`：允许跑完整骨架，仍保留意图未识别的事实。
5. 其他情况抛 `ValueError`，不把未确认意图默认视为业务识别成功。

普通召回路径固定返回 `node_search_embedding`、`node_search_embedding_hyde`、`node_query_kg`、`node_web_search_mcp` 四个名称；明确意图与显式 stub 使用同一组分支。即使方向在检索计划中禁用，对应节点仍返回该方向的跳过结果后参与汇合，避免汇合点等待永远不会执行的上游。短路路径保持只返回 `node_answer_output`。

日志：开始、完成和耗时；分支原因与并行召回数量；异常仅记录类型、代码位置和耗时。不要输出原问题、改写问题、历史或前置回答正文。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_graph.py`。正常骨架使用真实确认占位节点；明确意图、澄清及前置回答由测试替身提供，验证的是路由行为，不是主体识别准确率。
