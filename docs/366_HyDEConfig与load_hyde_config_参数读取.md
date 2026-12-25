# HyDEConfig 与 load_hyde_config：参数读取

位置：`app/query_process/agent/nodes/node_search_embedding_hyde.py`。

## 输入与输出

`load_hyde_config()` 通过共享 `load_search_settings()` 读取项目根 `.env`，不会覆盖已存在的进程环境变量。返回不可变 `HyDEConfig`，包含分别用于搜索和 LLM 调用的配置，以及生成 token 与字符上限。

`search_settings` 保持查询的 BGE-M3 模型、切片集合、数据库连接及长度配置。`llm_settings` 是独立替换副本，不改变搜索超时或原配置对象。

## 配置优先级与边界

| 参数 | 优先级或默认值 | 校验范围 |
| --- | --- | --- |
| 文本模型 | `HYDE_LLM_MODEL` → `LLM_DEFAULT_MODEL` → 现有共享模型 | 调用前必须非空 |
| 文本接口 | `OPENAI_API_BASE` → 现有共享接口 | 复用共享 URL 校验 |
| 文本密钥 | `OPENAI_API_KEY` → 现有共享密钥 | 调用前必须非空 |
| `HYDE_TIMEOUT` | 20 秒 | 1 至 30 秒 |
| `HYDE_MAX_ATTEMPTS` | 2 次 | 1 至 2 次 |
| `HYDE_MAX_TOKENS` | 512 | 整数，64 至 1024 |
| `HYDE_MAX_CHARS` | 1600 | 整数，128 至 4000 |

温度沿用共享配置中的 `LLM_DEFAULT_TEMPERATURE`。`HyDEConfig.__post_init__` 同时保护直接构造时的 token/字符上限，拒绝 bool 等非整数值。`.env.example` 已给出五项 `HYDE_*` 配置示例。

## 超时语义

20 秒是传给现有 HTTP 工具的单次读取超时，不是整个 HyDE 或整张图的 deadline。工具还有单次 10 秒连接超时，默认最多两次请求、指数退避及最长 60 秒的 `Retry-After` 等待；BGE 模型加载和检索也另外耗时。因此不能据此保证全过程在 Web 的 120 秒内结束。同步请求在外层任务取消后也不保证立即停止。

生成模型的 token 数与 BGE tokenizer 不同；`max_tokens` 不能替代查询编码器对组合文本的长度校验。

## 日志与验证

配置读取通过 `@log_step` 记录生命周期及脱敏失败位置，不输出配置对象、密钥、接口 URL。缺少模型配置由节点标记跳过，非法参数由节点记为配置失败。

`tests/check_search_embedding_hyde.py` 使用隔离环境验证模型/接口/密钥优先级、默认值、上下界、原搜索配置不变及显式 override。测试不能读取或打印真实密钥；不得将参数校验测试表述为真实服务调用成功。
