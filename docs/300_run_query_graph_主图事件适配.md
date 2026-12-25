# run_query_graph：主图事件适配

位置：`kb/web/query_runner.py`。

输入：独立 `WorkflowState`、异步 `emit(event, data)` 回调、`stream` 开关和可选 `history_store`。由 Web 任务管理器设置会话、任务、原问题、历史及显式骨架模式。历史工具经 QueryContext 传入 LangGraph Runtime；不深拷贝客户端、不写入状态、不在独立测试中自动连接数据库。

输出：允许发送给客户端的最终答案对象，由 `build_query_final` 构造；中途通过回调发出 `progress` 和可选 `delta`。接口层统一补充会话编号、任务编号、事件序号并负责发送一次 `final`。

进度同时包含 `done_list/running_list`（节点名称，按注册顺序稳定排列）及原有 node/label/status/percent。最终结果携带 `done_list` 和空 `running_list`。内部 `_history` 元数据仅供会话存储写入，服务层发送前剥离。

流程：创建已编译图 → 对输入深拷贝 → 调用 `astream_events(version="v2", context=QueryContext(history_store=history_store))` → 按节点名称及 `metadata.langgraph_node` 识别真实开始/结束事件 → 返回最终状态的白名单结果。当前八节点普通路线会产生16个运行/完成事件，不用定时器虚构进度；新增节点展示为“HyDE扩展检索”。意图确认节点在其运行阶段完成用户历史回填。

内部 `progress(node, status)` 发送 `node/label/status/completed/total/percent/done_list/running_list`。普通路线总数8；确认节点决定澄清或已有答案时总数改为2，其余6个节点发 `skipped`，不计作真实执行。查询方向内的 `STUB_NOT_IMPLEMENTED` 和节点已执行是不同概念；全局页面明确标注默认执行为流程验证。

文本增量仅接收答案输出节点的 `on_chat_model_stream` 可见内容，或未来该节点通过 `adispatch_custom_event("answer_delta", {"text": ...})` 发出的事件；内部意图识别模型内容不发送给前端。同一文本片段应只使用一种增量机制，避免重复输出。`stream=False` 抑制所有增量，最终答案仍完整返回。

Web 默认显式 stub 不调用检索模型和 Milvus，因此正常骨架不会生成任何 delta。测试中使用替身验证增量通道，不能据此宣称模型流式回答已经实现。新增 HyDE 不改变这一默认模式，也不会把内部假设答案当作最终回答增量推送。

日志：异步函数开始/完成/耗时、节点名称与完成数量；异常沿用 `log_async_step` 记录类型和位置。任何原始 LangGraph 事件中包含的状态、正文和模型响应均不直接记录或发送。

验证：`.venv/Scripts/python.exe -X utf8 tests/check_query_runner.py`，包含真实主图节点进度、澄清路线、状态不变、内部文本过滤与流式开关。接口验证见 `tests/check_query_web_service.py`。

参考：[LangGraph 流式执行](https://docs.langchain.com/oss/python/langgraph/streaming)；本项目已用当前安装版本实际验证节点生命周期与最终图事件。
