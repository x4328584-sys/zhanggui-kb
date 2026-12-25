# MilvusSDK日志脱敏

对应：`_SDKLogFilter.filter`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

pymilvus 发出的 LogRecord。

## 输出

修改后的安全 LogRecord，返回 True 允许输出。

## 流程

SDK 默认 RPC 错误包含原始异常和 traceback，可能携带查询表达式或服务响应。统一替换原始消息与参数，只保留代码位置，清除 exc_info、exc_text、stack_info；保留日志级别。该策略会降低 SDK 原始诊断信息量，业务日志另行保留异常类型。对已加载 SDK 日志器生效，不声明能拦截第三方直接 print 或原生 gRPC 输出。

## 日志

仅 SDK 代码位置，不输出异常原文。

## 验证

离线测试向 SDK 错误日志和异常同时注入标记，确认捕获日志无该标记且保留项目 RuntimeError 类型。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

