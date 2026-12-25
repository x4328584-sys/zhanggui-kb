# load_rrf_config：读取本次融合参数

实现：`app/query_process/agent/nodes/node_rrf.py`。

输入共享 state 的可选 retrieval_plan，输出 [RRFConfig](387_RRFConfig_融合参数约束.md)。不修改输入状态。

进程首次调用时读取根目录 `.env`，不覆盖已有环境。主图异步入口把首次文件读取交给工作线程。后续仍在每次请求读取计划、环境变量和默认值，优先级依次降低。两路候选列表合计超过 64 条时在工作线程融合，日常小池直接调用同步融合函数。重启服务可加载更新的 `.env`。同步调试入口保持不变。

映射为 RRF_K → rrf_k、RRF_TOP_K → rrf_top_k、RRF_QUESTION_WEIGHT → rrf_weights.question_vector、RRF_HYDE_WEIGHT → rrf_weights.hyde_vector。retrieval_plan 与 rrf_weights 必须为字典，权重只支持两种向量方向。字符串环境值转换后交给配置对象统一数值校验。

配置读取不调用模型或数据库。函数记录开始、完成、耗时及选定 k/TopK/权重，不输出全部环境、密钥或 state。非法参数向上抛出，由统一装饰器记录异常类型和代码位置。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_rrf.py`，覆盖默认值、计划覆盖环境、现有环境不被 `.env` 覆盖、不支持方向与非法数值。
