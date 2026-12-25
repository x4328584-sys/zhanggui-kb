# load_query_plan_config：查询规划模型配置

实现：`app/query_process/query_planning.py`。

## 输入与输出

从项目根 `.env` 与环境变量读取配置，已有环境变量优先，返回 `AnswerConfig`，使用既有异步 Chat Completions 传输封装。

| 配置 | 默认或回退 |
|---|---|
| `QUERY_PLAN_LLM_MODEL` | `LLM_DEFAULT_MODEL`，最后回退 `qwen-flash` |
| `QUERY_PLAN_LLM_BASE_URL` | `OPENAI_API_BASE` |
| `QUERY_PLAN_LLM_API_KEY` | `OPENAI_API_KEY` |
| `QUERY_PLAN_TIMEOUT` | 25 秒，范围 1 至 30 秒 |
| `QUERY_PLAN_MAX_ATTEMPTS` | 2，最多 2 次，仅用于传输层可重试故障 |
| `QUERY_PLAN_MAX_TOKENS` | 1800，仍受 AnswerConfig 上限约束 |

温度为 0，响应字符上限 10000。节点只做一次结构生成；错误 JSON 或无效计划不触发新一轮模型结构修复。传输重试和等待均受总时限限制，不是每次重试重新获得完整时限。

## 日志与验证

不输出服务地址、模型密钥、配置原文或模型响应。配置缺失由节点降级 single。离线测试使用假配置验证默认值、时间/重试上限以及 repr 无密钥，不进行真实模型调用。
