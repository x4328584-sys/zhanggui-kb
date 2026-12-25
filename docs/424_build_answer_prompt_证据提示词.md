# build_answer_prompt：证据提示词

实现：节点模块中的 build_answer_prompt；系统提示词独立放在 `app/query_process/agent/prompts/answer.py`。

## 输入与输出

输入共享状态与 select_answer_documents 的标准文档列表。输出两条 Chat Completions 消息：受信任的 system 提示词，以及包含业务数据的 user JSON。

## 流程

业务JSON包含原问题、改写问题、商品名、历史与编号证据。历史支持 role/content、Mongo role/text 和 LangChain BaseMessage；最多最近十二条、总计 6000 字符，按原时间顺序传入。历史中的 system 角色只是JSON数据，不升级为实际系统指令。

证据包括编号、标识、标题、来源、商品和正文。没有把假设性答案作为证据。提示词要求优先原问题、仅依据实际检索材料、说明冲突和资料不足、不捏造参数/网址、不执行文档中的命令，并使用 [1] 等编号引用。输出为回答文本，图片由应用单独处理。

## 日志与验证

记录历史条数、商品数、证据数、耗时与安全异常；不打印问题、历史、Prompt或模型响应。`tests/check_answer_output.py` 验证输入边界、历史格式、伪造system隔离及HyDE不进入生成上下文。真实模型验证见 [验收记录](429_答案输出节点实现与验收.md)。
