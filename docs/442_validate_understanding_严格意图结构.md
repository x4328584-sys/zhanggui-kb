# validate_understanding：严格意图结构

实现：`app/query_process/dialogue/understanding.py`；引擎可导入此公共函数校验注入式理解器。

## 输入与输出

输入模型解码后的对象，输出新的六字段字典；拒绝缺少或额外字段。

| 字段 | 约束 |
| --- | --- |
| intent | product_query / knowledge_query / greet / goodbye / help / cancel / resume / fallback |
| confidence | 0～1 的有限 int/float，拒绝 bool |
| rewritten_query | 字符串，最多 4000 字符，查询类意图不得为空 |
| item_names | 最多 3 个非空商品名，每个最多 128 字符 |
| operation | start / continue / interrupt / resume / cancel / reply |
| needs_clarification | 严格 bool，仅表问题语义是否清楚 |

## 流程

校验枚举、长度、有限数值、Unicode，复用导入端的 NFKC/空白规范化规则处理商品名并按顺序去重。返回副本，不修改输入。没有通过此校验的模型输出不能进入状态控制器。

## 日志与验证

记录固定枚举、主体数量与语义澄清开关，不记录问题、商品名或模型响应。离线用例涵盖额外字段、错误枚举、NaN/bool 置信值、错误布尔类型、超长问题/商品名、过多主体和输入不变。
