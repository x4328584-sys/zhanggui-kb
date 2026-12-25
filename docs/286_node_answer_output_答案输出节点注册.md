# node_answer_output：答案输出节点注册

本页保留早期骨架注册记录。2026-11-10已实现异步答案生成、图片、历史和FINAL，当前实现以 [答案输出主流程](428_node_answer_output_答案输出主流程.md) 为准；下列未实现描述仅对应最初骨架阶段。

位置：kb/query_process/node_answer_output.py。

输入：共享状态及可选 `reranked_chunks`、前置 `answer`、`intent_status`、`clarification_question`。

输出：普通路径返回空 answer / answer_citations，answer_status=stub、query_execution_mode=stub、retrieval_status=stub_complete。已有前置回答时保留其正文及引用；需要澄清且无前置回答时，透传 clarification_question，answer_status 与 retrieval_status 均为 needs_clarification。

流程：已支持前置回答或澄清文本的局部状态透传，以验证主图短路。Prompt构建、LLM流式DELTA、图片增强、MongoDB存档与FINAL信号仍未实现；stub_complete仅表示占位函数已调用，不代表真实业务完成。整个节点不生成模型内容、不推送前端事件。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py`，覆盖真实 StateGraph 的登记、重名检查、无边/路由、独立函数调用、输入不变、同步与异步日志及内容脱敏。此测试不编译主图、不调用外部服务。旧骨架兼容检查使用 tests/check_query_stubs.py。

已编译主图的前置回答/澄清短路验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_graph.py`。

