# Milvus操作日志与等待提示

对应：`_sdk_operation 及内部 progress`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

固定操作标识，例如 milvus_connect、hybrid_search_rpc、milvus_close；不传入业务正文。

## 输出

上下文管理器，无业务返回值；原异常重新抛给外层策略处理。

## 流程

操作前给已加载的 pymilvus 日志器安装幂等脱敏过滤器。复制当前日志上下文给等待线程，每 15 秒输出操作名和耗时。退出时 Event 停止并回收线程，无论成功或失败都执行。异常只提取类型和 traceback 的文件名、行号、函数名。

## 日志

INFO 周期性等待；ERROR 类型、代码位置及耗时。SDK 日志过滤器持续保留，避免未来同一日志器输出敏感异常。

## 验证

离线错误测试校验 SDK 和项目日志均不包含模拟敏感响应；真实连接、查询和关闭成功执行。15 秒提示属于长等待路径，真实测试耗时不足 1 秒未触发。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

