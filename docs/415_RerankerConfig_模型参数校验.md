# RerankerConfig：本地模型参数校验

实现：`app/lm/reranker_utils.py`。

## 输入与输出

构造不可变的 `RerankerConfig` 对象，不读取环境，不加载模型，不修改工作流状态。

| 参数 | 默认值 | 有效范围 |
| --- | --- | --- |
| model_path | 必填 | 非空本地目录字符串，是否存在由加载阶段检查 |
| device | auto | auto、cpu、cuda、cuda:N，其中 N 为非负整数 |
| use_fp16 | True | Python 布尔值 |
| batch_size | 4 | 1～64 的整数，不接受布尔值 |
| max_length | 1024 | 32～8192 的整数，不接受布尔值 |

## 流程

`__post_init__` 校验所有字段，非法输入抛出 `ValueError`。`max_length` 是问题、文档与特殊 token 的合计上限；超长输入在评分阶段截断，原文保持不变。CPU 推理始终使用 FP32，`use_fp16=True` 只在 CUDA 上生效。

配置不接受每次请求临时改变模型的状态字段。正常运行使用根目录 `.env`；环境读取由 [load_reranker_config](416_load_reranker_config_环境参数读取.md) 负责。

## 日志与验证

配置对象自身不打印日志；调用方生命周期日志记录失败类型与代码位置。离线检查覆盖默认值、整数范围、布尔类型、设备字符串，不需要 CUDA、模型或网络。
