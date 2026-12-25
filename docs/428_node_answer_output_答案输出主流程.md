# node_answer_output：答案输出主流程

实现：`app/query_process/agent/nodes/node_answer_output.py`；`kb/query_process/node_answer_output.py` 兼容原注册路径。节点为异步函数，正式查询注册表现在有三个异步节点。

## 输入与输出

输入为WorkflowState及可选Runtime[QueryContext]：原问题、改写问题、历史、商品、reranked_docs（兼容reranked_chunks）、前置answer、is_stream。独立存档要求session_id和task_id；Runtime中放入历史存储/事件回调，不把连接对象放进状态。

返回局部更新：answer、answer_status、answer_citations、image_urls、context_chunks、history_assistant_saved、retrieval_status和本节点轨迹。不修改传入状态。

## 五阶段流程

1. **检查前置答案。** 非空answer直接使用；需要澄清且没有answer时使用clarification_question。显式stub只验证原骨架逻辑，无模型/数据库/推送副作用。
2. **构建Prompt。** 无前置答案时选择预算内重排证据。无证据返回明确缺资料说明，不让模型猜测；正常情况结合问题、历史、商品与证据生成Prompt。
3. **生成与增量。** 调用异步generate_answer；is_stream=true时发送真实小块delta。前置答案或缺资料固定答复按64字符分块输出。非流式不发送delta。
4. **保存历史。** 独立节点调用utils.mongo_history_utils.save_chat_message，将助手文本、改写问题、商品、图片、引用以session/task/role幂等保存。保存失败向上抛出，不发布成功FINAL。
5. **最终推送。** 独立调用在存档后发送一次final，包含answer、status、image_urls，并兼容images及citations。Web运行采用延迟提交：节点返回结果，由服务先检查最终事件容量，再调用同一保存工具，最后发布一次final。避免节点与服务重复存档、提前发布或覆盖完整结果。

生成路径仅从实际上下文提取图片与来源；前置答案仅保留显式image_urls/answer_citations，不误用旧候选。答案最多12000字符；当前模型工具也限制相同上限。历史不可用时明确失败，不假称持久化成功。

## 配置、日志与验证

答案模型默认复用OPENAI_API_BASE/KEY及LLM_DEFAULT_MODEL/TEMPERATURE；可通过ANSWER_LLM_*覆盖。默认总超时60秒、最大2048 token、最多两次尝试；已推送正文后不重试，避免重复文本。详见 [模型配置](431_load_answer_config_答案环境配置.md)。

记录开始、前置/生成/无证据/stub分支、上下文与图片数量、存档状态、输出字段、耗时和失败；长等待每15秒报告进度。不记录正文、Prompt、模型响应、密钥或带签名URL。

离线入口为tests/check_answer_output.py；真实模型和远程Mongo验证为tests/check_answer_live.py。结果见 [验收记录](429_答案输出节点实现与验收.md)。Web默认仍是stub，意图识别/对齐与图谱业务尚未补全，本次不自动开启整条真实问答主图。
