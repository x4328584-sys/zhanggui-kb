# build_intent_messages：轻量意图上下文

实现：`app/query_process/agent/prompts/intent.py`。

## 输入与输出

输入当前 `query`、历史列表 `history`、轻量快照 `dialogue_state`；输出 system/user 两条模型消息。当前问题 1～4000 字符，历史仅取最近 12 条 user/assistant 文本，每条最多 2000 字符。

## 流程

只投影当前已确认商品，以及单个 pending 的 question、item_names、requested_slot、已确认商品和最多 9 项候选。过滤未知内部字段，不原地修改状态，不引入流程栈。

固定提示词区分：缺型号交给程序补槽，不能因此把 `needs_clarification` 设为 true；只补型号时 continue 并恢复 pending 原问题；已完成问答中的明确指代可继承已确认商品；新话题 start 不继承旧商品。候选始终未确认，不能默认选第一个。复合问候按实际业务问题分类。

模型只能理解/改写，不能生成事实答案、执行工具或输出动作代码。问题、历史及候选均作为不可信数据提供；真正的路由与候选确认由引擎实施。

## 日志与验证

INFO 仅记录问题字符数、历史条数、已确认数量和是否有 pending。离线测试验证白名单投影、历史截限、输入不变、未确认候选与已确认主体分离以及关键提示规则存在。提示规则的实际识别效果还需真实模型案例验证，不能仅凭 mock 声称语义准确率。
