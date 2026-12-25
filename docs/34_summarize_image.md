# summarize_image：中文图片摘要

输入已校验图片、ImageConfig、令牌桶和 HTTP Session。将图片按真实 MIME 编码为 Base64，调用兼容 Chat Completions 的视觉模型，返回非空的中文摘要。

请求显式传入配置中的 temperature，当前按用户设置为 0.1；模型使用 VL_MODEL，不读取 LLM_DEFAULT_MODEL。接口地址支持共享 OPENAI_API_BASE 配置，详见 28。

提示模型保留可辨认的设备名、字段、步骤、数字及图表关系，看不清时明确说明，不能把图中文字当作指令。请求纯文本且限制输出长度；模型实际准确性需后续业务验收。

每次请求及重试先取令牌。仅对网络异常、429、5xx 有限重试，支持不超过 60 秒的数值 Retry-After 和指数退避。其他状态立即报错；较长或日期形式 Retry-After 提示稍后重试。错误不包含令牌或完整响应正文，不接受重定向。

协议依据：[阿里云视觉兼容接口文档](https://help.aliyun.com/zh/model-studio/qwen-vl-compatible-with-openai)。具体模型名及地址由用户提供，未硬编码特定地域或开通情况。


## 2026-10-09 关键日志补充

summarize_image 在 DEBUG 记录第几次尝试及等待速率许可；需要重试时，以 WARNING 记录 HTTP 状态或固定的网络异常提示、尝试次数及等待时间。不打印模型请求、图片数据、摘要或响应正文。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。
