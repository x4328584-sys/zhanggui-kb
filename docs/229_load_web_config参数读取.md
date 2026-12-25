# WebConfig / load_web_config

实现：`kb/web/file_import_service.py`。

## 输入

WEB_OUTPUT_DIR、WEB_MAX_FILE_BYTES、WEB_MAX_FILES、WEB_CORS_ORIGINS、MINIO_PDF_DIR。

## 输出

不可变WebConfig；默认100MiB/文件、10个文件、outputs/web。

## 流程

大小/数量范围和对象前缀校验；相对输出路径按项目根目录解析。默认原文件MinIO前缀zhanggui-images/pdf_files，适配当前应用账号权限，使用既有MINIO_BUCKET。

## 日志

启动阶段记录配置模式；不输出密钥。

## 验证

配置在TestClient中使用独立临时目录；非法配置抛ValueError。
