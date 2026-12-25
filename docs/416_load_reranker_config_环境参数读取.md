# load_reranker_config：读取模型运行参数

实现：`app/lm/reranker_utils.py`。

## 输入与输出

无参数，返回校验后的 `RerankerConfig`。从项目根目录 `.env` 读取，已有进程环境优先，`load_dotenv(..., override=False)` 不覆盖进程变量。

| 环境变量 | 默认值 |
| --- | --- |
| RERANKER_MODEL_PATH | models/bge-reranker-v2-m3 |
| RERANKER_DEVICE | auto |
| RERANKER_USE_FP16 | true |
| RERANKER_BATCH_SIZE | 4 |
| RERANKER_MAX_LENGTH | 1024 |

## 流程

先读取布尔与整数配置，再构造不可变配置对象进行范围校验。布尔值支持 true/false、1/0、yes/no、on/off，忽略首尾空格和大小写。路径中的相对目录以项目根目录为基准，在模型加载时解析。

无效的布尔、整数或越界参数抛出 `ValueError`。不在此阶段加载权重或执行 GPU 操作。

## 日志与验证

记录开始、完成、设备、精度开关、批大小、最大 token 数与耗时；不输出 `.env` 内容、路径原始配置或其他环境值。异常日志仅包含类型和代码位置。

使用 mocked 环境和 `load_dotenv` 测试默认值、覆盖值、无效值，不修改真实 `.env`。正常评分通过 `score_documents → load_reranker_config → score_pairs` 调用。
