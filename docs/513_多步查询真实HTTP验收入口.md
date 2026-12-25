# 多步查询真实HTTP验收入口

运行 `.venv/Scripts/python.exe -X utf8 tests/check_multiquery_live.py`。要求本地Web运行最新代码，已有文本模型、BGE、Milvus、Reranker、Mongo配置和已导入华为B3-241H指南。

依次提交独立并行问题、依赖两步问题、普通单问题。通过实际POST/query及SSE收集ready/progress/delta/final；检查复杂路线四个父节点、子题进度和第二轮完成、简单路线八节点、正文引用编号、增量与最终答案一致及Mongo每轮仅一条用户/助手消息。

使用随机独立会话，开始前核对为空；完成后仅删除该测试会话并回读为空。程序每15秒输出等待状态，报告仅保存枚举、数量、耗时、断言结果，不保存问题/答案/证据正文或密钥。实际调用会产生正常模型费用；它验证三个功能场景，不代表系统质量或性能基准。

输出位于outputs/multiquery_live/运行编号/report.json。代码异常与传输错误只记录类型；服务日志继续按节点记录状态与代码位置。
