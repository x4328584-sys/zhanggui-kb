# POST /upload — upload_files

实现：`kb/web/file_import_service.py`。

## 输入

multipart/form-data，字段名files，可重复提交；BackgroundTasks由FastAPI注入。

## 输出

HTTP200：code=200/message/task_ids；非法请求400/413/422，保存异常500。

## 流程

先校验全部名称/声明大小；每文件UUID+日期目录→本地分块保存→MinIO归档→upload_file完成→登记后台任务。MinIO失败按教程继续本地处理并保留warning；本地保存失败不登记任何后台任务，将已创建任务标记failed。关闭上传临时句柄，后台只使用已落盘路径。

## 日志

阶段、数量、输出位置，失败类型；不记录请求正文。

## 验证

多文件、同名隔离、MinIO失败、存储异常、大小和格式检查。
