# save_uploaded_file

实现：`kb/web/file_import_service.py`。

## 输入

UploadFile、独立任务目录中的target、max_bytes。

## 输出

实际字节数和已校验源文件。

## 流程

1MiB分块写入，超限413，校验PDF头或UTF8非空Markdown；本次失败清理不完整文件。

## 日志

开始/完成/输出位置/字节数；每8MiB进度；失败只记类型和代码位置。

## 验证

伪PDF、空文件、编码错误、超限、有效MD落盘。
