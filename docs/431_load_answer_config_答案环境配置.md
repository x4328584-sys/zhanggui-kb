# load_answer_config：答案模型环境读取

实现：`app/lm/answer_utils.py`。

## 输入与输出

无参数，返回校验后的 `AnswerConfig`。根目录 `.env` 通过 `load_dotenv(..., override=False)` 加载，已有进程环境优先。

| 环境变量 | 空值回退 |
| --- | --- |
| ANSWER_LLM_MODEL | LLM_DEFAULT_MODEL，再回退 qwen-flash |
| ANSWER_LLM_BASE_URL | OPENAI_API_BASE |
| ANSWER_LLM_API_KEY | OPENAI_API_KEY |
| ANSWER_LLM_TEMPERATURE | LLM_DEFAULT_TEMPERATURE，再回退 0.1 |
| ANSWER_LLM_TIMEOUT | 60 |
| ANSWER_LLM_MAX_TOKENS | 2048 |
| ANSWER_LLM_MAX_CHARS | 12000 |
| ANSWER_LLM_MAX_ATTEMPTS | 2 |

## 流程

读取并去掉首尾空格；专用参数为空时复用共享文本模型。数值转换后交给 `AnswerConfig` 校验。必需服务地址、密钥缺失或配置值无效时抛出安全的 `ValueError`，不把环境变量原文放入报错。

不修改 `.env`，不加载嵌入或重排序模型，不连接 MongoDB。预先已有答案、无证据等不需要 LLM 的分支由节点决定跳过，因此可避免无必要读取配置和请求。

## 日志与验证

记录读取阶段的开始、完成、耗时；失败日志仅含异常类型与代码位置。用 mocked 环境和 dotenv 验证共享回退、专用覆盖、空白值回退及非法数值，不读取真实凭据。
