# extract_search_context：查询与商品范围提取

位置：`app/query_process/agent/nodes/node_search_embedding.py`。

## 输入与输出

输入为共享 `WorkflowState` 的只读快照。返回 `(query: str, item_names: list[str])`；问题去除首尾空白，商品名称保序去重。

## 流程

问题优先级为 `rewritten_query` → `rewritten_question` → `original_query` → `original_question`。显式出现的 `rewritten_query` 即使为空也必须校验，不回退为旧问题；后续候选的空字符串允许继续回退。最终问题必须为非空字符串，原始长度不能超过 16000 字符。

有 `item_names` 时以它为准，包含空列表的情况；没有此键才从 `confirmed_entities` 的 `name` 提取。商品列表最多 50 项，每项必须非空，UTF-8 编码不超过 512 字节。校验后按原有顺序去重，不悄悄修正非法名称或扩大查询范围。

空商品列表表示检索所有生效切片；`None`、字符串代替列表、空名称、非字符串名称等均报 ValueError，不能降级为无过滤全库检索。本函数不连接服务、不生成向量、不修改 state。

## 日志

`@log_step` 记录开始、完成、耗时和异常类型/代码位置。INFO 仅记录查询字符数、商品数量及范围类别，不输出原问题、改写内容和名称。

## 验证

使用 `tests/check_search_embedding.py` 的问题别名、商品过滤输入用例，核对显式新字段优先级、非法新字段拒绝、旧字段兼容、去重和输入不变。字符长度校验与后续 tokenizer 的 token 上限是两项不同限制。
