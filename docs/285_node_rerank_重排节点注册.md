# node_rerank：重排节点注册

本页保留最初骨架注册阶段的记录。2026-11-10 已补全三阶段业务，当前实现与状态输出以 [node_rerank 主流程](412_node_rerank_三阶段主流程.md) 为准；以下空输出仅适用于显式 stub 测试。

位置：kb/query_process/node_rerank.py。

输入：retrieved_chunks（RRF本地结果）和 retrieval_results.web_search.chunks。

输出：reranked_chunks 为空列表。

流程：预留合并两个候选池、重排模型精确打分及断崖阈值截断，目标最多10条。本轮只记录两个池的数量，不合并、不打分、不加载模型。

日志：节点均记录开始、完成、耗时、stub标记，适用时记录数量和分支状态；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py`，覆盖真实 StateGraph 的登记、重名检查、无边/路由、独立函数调用、输入不变、同步与异步日志及内容脱敏。此测试不编译主图、不调用外部服务。旧骨架兼容检查使用 tests/check_query_stubs.py。

