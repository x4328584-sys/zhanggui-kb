# node_rrf：RRF融合节点注册

主实现：`app/query_process/agent/nodes/node_rrf.py`；`kb/query_process/node_rrf.py` 保持兼容导出，现有注册表无需更换名称。

输入：retrieval_results 中 question_vector、hyde_vector 的有效结果；缺少对应分支时读取 embedding_chunks、hyde_embedding_chunks（兼容 hyde_chunks）。不读取图谱或 Web 作为计分来源。

输出：rrf_chunks 与 retrieved_chunks 两份独立的融合结果，每条添加 rrf_score；附加当前节点执行轨迹。显式 stub 模式或无有效候选时输出空列表。

流程：主图保留等待 `node_search_embedding`、`node_search_embedding_hyde`、`node_query_kg` 三个上游完成的汇合关系。实际算法仅融合普通向量与 HyDE，两路默认同权、k=60、Top10；按集合与主键识别同切片，路内只计分一次，跨路累加。详细步骤见 [node_rrf 主流程](389_node_rrf_两路向量融合主流程.md)。图谱仍占位，Web 留给后续重排阶段。

日志：节点记录开始、完成、耗时、stub 分支、来源状态、配置、各路数量、去重数量和输出位置；错误仅记录类型和位置。注册函数记录节点数量，不输出状态/凭据/问题/历史/正文/模型响应。get_query_node_registry 是无副作用的映射构造，不单独发日志。

验证：算法及状态检查使用 tests/check_rrf.py；`.venv/Scripts/python.exe -X utf8 tests/check_query_registration.py` 覆盖真实 StateGraph 的登记、重名检查、无边/路由、独立函数调用、输入不变、同步与异步日志及内容脱敏。注册测试不编译主图、不调用外部服务；旧骨架兼容检查使用 tests/check_query_stubs.py。

