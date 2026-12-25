# archive_source_file

实现：`kb/web/file_import_service.py`。

## 输入

task_id、source、WebConfig。

## 输出

MinIO指定桶中新对象，无公开链接返回。

## 流程

复用image配置和MinIO客户端；对象名为MINIO_PDF_DIR/日期/task_id/文件名，避免教程同日同名覆盖。固定受支持的MIME；无需新增桶或扩大权限。

## 日志

开始/完成/耗时；SDK等待提示；不输出带签名URL和凭据。

## 验证

Web测试使用替身；归档失败时明确warning并继续本地流程。
