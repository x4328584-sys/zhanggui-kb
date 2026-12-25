# validate_upload_name

实现：`kb/web/file_import_service.py`。

## 输入

UploadFile.filename。

## 输出

合法文件名；非法抛HTTP400。

## 流程

仅PDF/MD/Markdown；拒绝路径分隔符、控制字符、Windows保留名和过长名称，避免路径穿越。multipart解析器可能先去除浏览器提供的Windows路径前缀，最终只使用校验后的basename。

## 日志

由上传阶段报告失败；不打印不可信名称。

## 验证

类型、../穿越、AUX保留名测试。
