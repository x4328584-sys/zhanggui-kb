# complete_catalog_question：补类别恢复型号清单

实现：app/query_process/dialogue/consistency.py。

输入：当前回复、服务器保存的 dialogue_state。输出：能够明确补全时返回含原主体和新类别的完整清单问题，否则返回空字符串。不原地修改状态。

流程：仅对 requested_slot=question、没有已选型号、原问题已识别为缺类别清单的 pending 生效。用户回复“显示器”“是手机”等明确类别时，从原 pending 提取主体，生成“原主体的该类别有哪些型号？”。不接受模型替换品牌或继承历史设备。类别尚未补全的普通续问保留原 pending 范围，继续追问类别。

持久化：继续使用 version=1 的 question 槽位，不新增 WorkflowState 或 Mongo 快照字段。跨进程恢复后仍可从原 pending 识别类别追问。用户改问新的完整问题时由新主题流程替换 pending。

日志：记录开始、补充成功、完成及耗时；不记录品牌、类别或回复原文。

验证：tests/check_intent_topic_consistency.py 覆盖 JSON 持久化往返后补类别、模型把补充回复再次改写为旧品牌、未补全回复保持原问题。原 tests/check_dialogue_persistence.py 继续验证 Mongo/API 快照协议。
