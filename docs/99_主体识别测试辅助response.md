# response

代码：`tests/check_items.py`。

构建可作为上下文管理器的HTTP模拟响应，用于网络状态、JSON与重试边界。只包含测试虚构数据，不连接服务。

验证：`python tests/check_items.py`；其中外部Embedding和Milvus采用模拟响应，真实配置补齐后还需联调。
