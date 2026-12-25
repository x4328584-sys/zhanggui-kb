# _answer_context：问题与商品提取

实现：`app/query_process/agent/nodes/node_answer_output.py`。

## 输入与输出

输入 WorkflowState，返回 original_query、rewritten_query、item_names。原问题兼容 original_question，改写问题兼容 rewritten_question；未提供改写字段时使用原问题。单个问题最多 16000 字符，原值必须为字符串。

## 流程

item_names 已提供时采用该列表，包括明确空列表；未提供时从 confirmed_entities 提取名称。名称必须是非空字符串，每项不超过 512 字符、最多 100 项，去重保持原顺序。返回新字典和新列表。

前置答案可不提供问题；正常生成或无证据答复要求原问题/改写问题至少一项有效。该分支限制由主节点及 Prompt 函数执行。

## 日志与验证

纯字段工具不输出输入；父节点记录分支，Prompt函数仅记录主体数量，错误由父函数安全日志定位。`tests/check_answer_output.py` 验证兼容字段、主体与改写信息进入 Prompt、输入不变和非法输入拒绝。
