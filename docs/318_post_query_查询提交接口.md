# post_query / QueryService.wait_result

位置：`app/query_process/api/query_service.py`。

输入：规范或旧别名查询 JSON。

输出：流式 202；非流式成功 200 完整结果。

流程：先 submit 读取历史、保存原问题、创建共享状态与独立后台任务；后台经同模块 run_query_graph 调用现有 LangGraph 事件适配器。is_stream=true 在任务登记后返回202，客户端随后订阅SSE；is_stream=false（默认）shield 等待共享后台任务，断开请求不取消任务。图结果先校验、存档，再发布唯一final；成功返回200，失败按QUERY_TIMEOUT/HISTORY_UNAVAILABLE/SERVICE_STOPPED等映射500/503/504。活动会话提交409，其他会话独立运行。

日志与验证：INFO记录接收、流式/非流式分支、等待及返回状态；后台日志记录阶段、节点数量、耗时和异常类型/位置，不记录问题答案。验证响应早晚、默认非流式、history_store注入、状态隔离、answer/done_list/message与错误状态。新增 tests/check_query_api_core.py 验证新入口真正用于默认任务执行。

验证入口：`tests/check_query_web_service.py`、`tests/check_query_history.py`；真实逐帧传输见 `tests/check_query_sse_transport.py`。
