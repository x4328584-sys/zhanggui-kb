# AnswerConfig：答案模型参数

实现：`app/lm/answer_utils.py`。

## 输入与输出

输入模型配置，返回不可变 `AnswerConfig`。`model`、`base_url`、`api_key` 不参与 repr，避免调试输出暴露模型、地址或凭据。

| 字段 | 默认值 | 校验 |
| --- | --- | --- |
| model | 必填 | 非空字符串，最多 200 字符 |
| base_url | 必填 | HTTP/HTTPS API 根地址，无用户名、密码、查询参数或片段 |
| api_key | 必填 | 非空字符串，不含空白字符 |
| temperature | 0.1 | 有限数值，0～2 |
| timeout | 60 | 有限数值，1～300 秒 |
| max_tokens | 2048 | 整数，1～8192 |
| max_chars | 12000 | 整数，1～12000 |
| max_attempts | 2 | 整数，1～3 |

## 流程

在构造阶段校验参数，拒绝布尔值冒充数值、NaN、Infinity、非法端口和包含凭据的地址。地址填写兼容 API 根路径，例如 `/compatible-mode/v1`，工具自行追加 `/chat/completions`。

max_tokens 控制请求的模型输出预算；max_chars 是本地正文保护上限，超过时失败而不是静默截断。总 timeout 包含连接、读取、增量回调、有限重试和退避。配置对象不读取环境、不联网、不修改状态。

## 日志与验证

配置本身不打印日志；调用阶段仅记录参数上限和数量，错误仅记录类型与代码位置。离线测试检查字段边界、非法地址、不可变性和 repr 不含敏感字段，不需要真实密钥或网络。
