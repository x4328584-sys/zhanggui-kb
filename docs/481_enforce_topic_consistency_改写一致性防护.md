# enforce_topic_consistency：改写一致性防护

实现：app/query_process/dialogue/consistency.py；入口接入 understanding.validate_understanding 与 engine.process_dialogue_turn。

输入：当前原句、通过六字段结构校验的理解结果、服务器会话快照及是否存在历史。输出：深复制后的同一六字段对象，不新增模型字段、不修改输入、不调用远程服务。

流程：

1. 显式型号清单统一为 knowledge_query，item_names 为空；缺类别才追问。补类别只能继承原清单主体。
2. start/interrupt 保留当前原句作为 rewritten_query，不接受历史重新组合的句子。
3. 有上下文时，新主题商品名必须在当前原句中有字面依据；不受支持的商品名移除并转澄清，防止其进入主体对齐和检索过滤。
4. 模型声称 continue，但显式主体在改写中消失，或该主体不能由已确认商品支持时，隔离旧范围。主体漂移转澄清；明确的新主题按原句继续处理。
5. 正常代词续问、问题省略、待补型号与服务器候选序号保留既有处理逻辑。

understanding 保留原有最多两次格式尝试和总超时。语义保护采用本地保留原句或追问，不增加每轮模型调用。引擎再次执行同一保护，确保注入式理解实现也不能绕过边界。

日志：INFO 记录分支、是否改变改写、商品数量；WARNING 记录主体漂移、移除商品数量。全部日志只含结构事实，不输出用户正文、模型响应或凭据。

验证：tests/check_intent_topic_consistency.py 验证 start 原样事故、interrupt、错误 continue、改写同时保留新旧主体、无额外模型轮次及日志隐私。tests/check_intent_tools.py 验证严格结构、格式重试、总超时与取消不变。
