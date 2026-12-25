# load_intent_config：意图理解模型配置

实现：`app/query_process/dialogue/understanding.py`。

## 输入与输出

无参数；读取项目根 `.env`，已有进程环境优先，返回不可变 `AnswerConfig`。不改写配置文件。

| 参数 | 空值回退 |
| --- | --- |
| INTENT_LLM_MODEL | LLM_DEFAULT_MODEL，再回退 qwen-flash |
| INTENT_LLM_BASE_URL | OPENAI_API_BASE |
| INTENT_LLM_API_KEY | OPENAI_API_KEY |
| INTENT_LLM_TEMPERATURE | 0，独立于回答模型温度 |
| INTENT_LLM_TIMEOUT | 30 秒 |
| INTENT_LLM_MAX_TOKENS | 1600 |

## 流程

数值转换后复用 `AnswerConfig` 校验 URL、凭据格式、有限数值及上限。正文上限固定 8000 字符；传输最多尝试 2 次。格式纠正由上层另控制最多 2 次，但两层始终共享 `understand_turn` 的总时限。答案配置 `ANSWER_LLM_*` 不影响意图专用设置。

## 日志与验证

日志记录开始、完成、耗时；失败只记录异常类型和代码位置，不含模型地址/密钥原文。配置对象 repr 隐藏敏感字段。`tests/check_intent_tools.py` 隔离 dotenv 和环境变量，验证共享回退、独立覆盖、非法超时及 repr 脱敏。没有通过此测试读取实际密钥。
