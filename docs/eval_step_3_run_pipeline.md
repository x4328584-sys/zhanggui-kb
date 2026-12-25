# Step 3 主图推理与证据提取

实现位于 `kb/eval/pipeline.py`。调用 `await step_3_run_pipeline(questions, local_only=True)`，输入按 CSV 顺序排列的问题列表。返回 `answer`、`contexts`、`answer_status` 三个等长列表，索引和输入逐题对应。

每批编译一次 `build_query_graph()`。每题新建独立任务及会话编号、空历史和非流式状态，调用 `ainvoke`。入口直接调用图，绕过 QueryService 的历史读取、提交和持久化。运行上下文中 `history_store=None` 使确认节点跳过历史回填，`defer_answer_persistence=True` 使答案节点跳过共享历史工具，两者一起禁用 MongoDB 读写。见 [Web 方向限制](eval_web_policy.md)。

答案节点把最终 Prompt 中按顺序排列的文档正文写入 `context_chunks[].text`，其中已经应用单题或多步的来源选择、去重和长度裁剪。评估直接从这里提取文本，保留空上下文；不以重排候选或未裁剪原文补充。答案单独[清除数字引用](eval_strip_citations.md)。澄清与证据不足均保留真实状态和回复。单题抛出异常时，对应行返回空答案、空证据和 `error:<异常类型>`，继续下一题。取消请求仍会终止批次。

INFO 记录批次开始、是否允许 Web、题号、状态、采纳数、耗时、输出字段及每 15 秒一次的等待进度。ERROR 记录失败题号、异常类型和代码位置。日志不含题目、证据正文、答案或异常消息。本函数只返回内存结果，缓存交由 CLI 写出。

在项目根目录运行 `.venv/Scripts/python.exe -X utf8 tests/check_eval_pipeline.py -v`。离线测试在实际编译主图上隔离外部调用，逐字比对发送给答案模型替身的文本与输出，覆盖单题、多步、失败、澄清、无证据及 Web 开关，并断言存储构造、读写和网络连接均未触发。
