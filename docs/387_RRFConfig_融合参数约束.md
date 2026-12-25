# RRFConfig：融合参数约束

实现：`app/query_process/agent/nodes/node_rrf.py`。

## 输入与输出

`RRFConfig(...)` 接收四个参数，返回不可变配置对象；`__post_init__` 在构造阶段验证数值。各参数与读取函数的配置来源对应如下：

| 字段 | 默认值 | 环境变量 | 单次计划 |
| --- | ---: | --- | --- |
| k | 60 | RRF_K | rrf_k |
| top_k | 10 | RRF_TOP_K | rrf_top_k |
| question_weight | 1.0 | RRF_QUESTION_WEIGHT | rrf_weights.question_vector |
| hyde_weight | 1.0 | RRF_HYDE_WEIGHT | rrf_weights.hyde_vector |

配置类本身不读取环境或状态。来源优先级由 [load_rrf_config](392_load_rrf_config_读取本次融合参数.md) 处理。

## 校验与示例

```python
state["retrieval_plan"] = {
    "rrf_k": 60,
    "rrf_top_k": 10,
    "rrf_weights": {"question_vector": 1.0, "hyde_vector": 0.8},
}
```

k 为 0～1000000 的整数；节点 TopK 为 1～1000 的整数；每路权重为 0～1000000 的有限非负数，至少一路大于 0。不接受布尔值充当数值、NaN、Infinity、负数或不支持的权重方向。`_valid_weight` 封装权重有效性判断。

权重不归一化；两路同乘正系数不会改变排名，但会缩放 RRF 分数。RRF 权重描述“普通向量与 HyDE”两路的重要性，与各上游 Milvus 内部 Dense/Sparse 的 0.8/0.2 权重是不同层次。

不修改传入状态，不涉及模型、网络调用或远程数据库操作。

## 日志与验证

读取函数记录开始/完成、k、TopK、两路权重；配置错误记录异常类型与代码位置。配置中不包含密钥，仍不输出全部环境变量或完整 state。

`.venv/Scripts/python.exe -X utf8 tests/check_rrf.py` 检查默认值、不可变配置、0 权重及非法数值；配置类本身不独立打印日志，异常由调用方的生命周期日志记录。
