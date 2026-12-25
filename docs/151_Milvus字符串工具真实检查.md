# check_live

文件：`tests/check_milvus_filters.py`。

## 输入与输出

使用项目 .env 的服务器连接配置。返回脱敏验收字典；服务或断言失败抛异常。

## 流程

创建唯一命名 `zhanggui_escape_probe_<uuid>` 集合，先确认该名字不存在。
字段为 INT64 主键、VARCHAR label、2 维测试向量；Strong 一致性保证插入后可见。
写入 13 个原始特殊字符串，逐个用转义条件查询，确保恰好命中自身主键；加不同后缀必须无命中。
再验证两项 IN 条件与空 IN。finally 仅清理本次创建的集合并关闭连接；清理失败不会生成成功报告。
不改动既有业务集合，不调用模型。

## 日志

每完成一个样本输出进度、集合清理状态和阶段耗时；SDK 异常使用既有脱敏上下文。
不会输出 label 内容、过滤条件、凭据或向量。

## 验证

`.venv/Scripts/python.exe tests/check_milvus_filters.py --live` 已通过。
报告：`outputs/deployment/milvus_filters_3dd6c7bc5abf4f2a86bd495d54207fee.json`；
日志显示本次专用临时集合已清理。

