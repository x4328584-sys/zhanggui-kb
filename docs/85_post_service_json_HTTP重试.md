# post_service_json

代码：`kb/import_process/item_services.py`。

发送 JSON POST，禁止重定向。网络故障、429、5xx 有界重试；401/403 等直接失败。尊重数值 Retry-After，超过60秒或日期格式交由稍后重新运行。只返回 JSON 对象；不打印正文、密钥、完整URL或原始异常。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
