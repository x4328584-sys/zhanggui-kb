# QueryContext：历史依赖注入

实现：`kb/query_process/context.py`。输入同一应用复用的历史存储对象，输出冻结的QueryContext。HistoryWriter协议限定configured及update_user_context，不要求节点持有Web服务对象。

流程：QueryService默认runner通过partial绑定自身history_store → run_query_graph使用`astream_events(..., context=QueryContext(history_store=...))` → StateGraph的context_schema声明该类型 → 异步节点通过Runtime访问。客户端不写入WorkflowState；状态只存问题、历史和history_user_saved等可序列化业务数据。

`history_store=None` 时确认节点跳过用户消息更新。独立调用真实答案节点还需指定 `defer_answer_persistence=True` 才会跳过助手消息保存，否则共享历史工具会创建自己的存储对象。评估入口直接调用主图，绕过 Web 服务的历史读取及延后提交，并同时设置这两个字段。不同并发任务的 context 独立，冻结容器且存储字段 repr=False，避免意外展示连接信息。

`allow_web_search` 默认 `True`，保留普通调用的原有检索方向。显式设为 `False` 时，确认节点会从本轮生成的计划中去除 Web 方向。单题、子查询规划和子查询执行共同使用该计划。见 [评估检索方向](eval_web_policy.md)。

日志：此数据容器不输出日志；节点记录是否注入、执行阶段与结果数量。验证入口：tests/check_node_confirmation_history.py，覆盖实际事件流注入、并发隔离、不修改输入和无隐式外连。

机制参考：[LangGraph Runtime context](https://docs.langchain.com/oss/python/langgraph/graph-api#runtime-context)。已用项目安装版本1.2.11验证。
