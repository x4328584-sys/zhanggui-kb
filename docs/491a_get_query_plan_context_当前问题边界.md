# get_query_plan_context：提取当前问题与可用方向

实现：`app/query_process/query_planning.py`。

## 输入与输出

输入共享状态，优先读取非空 `rewritten_query/rewritten_question`，否则兼容 `original_query/original_question`。返回独立的 `query/original_query/item_names/use_hyde/use_web` 字典。

## 流程与边界

问题最多 4000 字符；商品为最多 3 个非空名称，每个最多 128 字符。商品范围从父 `item_names` 读取，去除重复但不猜测新商品。HyDE、Web 是否允许来自 `retrieval_plan.enabled_directions`，不读取历史和候选主体。

结果用于构造提示词、校验规划和单题回退；任一调用均不修改父状态。输入无有效问题或范围类型无效时抛出错误，避免对无效输入发出模型或检索请求。

## 日志与验证

生命周期日志只有函数名、耗时及脱敏异常位置。离线测试验证旧字段兼容、空问题、无效范围、深复制和下游范围限制。
