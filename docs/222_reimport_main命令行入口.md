# reimport_chunks.main

实现位置：`reimport_chunks.py`。

## 输入

--backup、--collection，可选--verify-only。

## 输出

成功退出0，失败退出1；独立日志目录。

## 流程

从项目.env加载配置，创建独立输出目录及日志，再调用reimport_saved_chunks；失败不输出异常消息正文。

## 日志

复用业务阶段日志；错误类型；输出报告位置。

## 验证

执行真实迁移及verify-only；检查退出码。
