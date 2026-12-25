# build_intent_messages：当前主题优先与清单隔离

实现：app/query_process/agent/prompts/intent.py。

输入：当前原句、有界会话历史、服务器轻量上下文。输出：system 与 user 两条消息；仍使用既有严格六字段模型协议。

流程：在原有最多 12 条历史和商品上下文投影上增加主题规则：start/interrupt 的改写保留原句；显式新主体优先于历史；型号清单不应索要一个具体型号。能由当前原句确定的显式清单新主题在发送模型前去掉旧历史、旧 confirmed_entities 和旧 pending。正在补清单类别时，只保留相关待补问题，移除历史与旧已确认商品。

边界：其他补型号、服务器候选与代词续问沿用原有上下文；提示词规则之外仍由本地一致性防护兜底。即使模型遵守 JSON 格式却返回旧品牌，也不能直接进入错误范围检索。

日志：原有输入长度、投影数量、待澄清标记保持；新增显式清单隔离、补类别分支日志，无正文。

验证：tests/check_intent_tools.py 原有投影/12条限制断言不变；tests/check_intent_topic_consistency.py 验证新清单发送给模型的载荷中不存在旧品牌和旧设备。
