# build_query_final：查询结果白名单

位置：`kb/web/query_runner.py`。

输入：主图结束后的共享状态。输出：`answer/citations/images/status/mode` 及可选 `message`。不返回全文共享状态、向量、任务内部配置或未选中的检索切片。

流程：校验答案为文本且长度不超过20万字符 → 将答案结束状态映射到 `stub/completed/needs_clarification/failed` → 从最多50个引用中提取 `evidence_id/file_title/source_type/source_url` → 返回结果。底层 SSE 单事件字节上限更严格，超限由任务管理器返回明确失败。

骨架结果以独立 `message` 说明“查询流程已跑通，当前为流程验证模式，未执行真实检索及答案生成。”，普通骨架答案仍为空；这描述本轮 stub 执行方式，不否认问题向量和 HyDE 已有真实实现。不将提示或虚构内容当作模型答案。前置澄清文本原样透传；未返回有效结束状态时抛异常，防止误报完成。

图片增强节点尚未实现，因此 `images=[]`。引用属于接口返回数据，不记录到日志。

另提供内部 `_history`：`rewritten_query` 来自共享状态 `rewritten_question`，`item_names` 来自 `confirmed_entities[].name` 去重且最多50个。服务层保存历史后删除这个内部字段，不向 HTTP/SSE 发送。没有为历史字段另建工作流状态或修改传入对象。

日志：开始、结果状态、引用/图片数量、完成及耗时；失败只记录异常类型和代码位置。

验证：`tests/check_query_runner.py` 检查骨架提示与答案隔离、澄清保留、引用额外字段剔除、未完成状态拒绝。
