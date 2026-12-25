# run_graph_task

实现：`kb/web/file_import_service.py`。

## 输入

task_id、local_dir、local_file_path；service包含store/runner/lock。

## 输出

无响应体；更新任务状态。

## 流程

BackgroundTasks在响应后执行；导入锁串行运行以控制模型资源。task_id关联日志上下文；pending排队→processing→逐节点进度→确认milvus_import_status=complete→completed；异常failed，继续其他文件。

## 日志

任务等待、主图阶段、终态；异常仅类型/位置。

## 验证

后台等待时轮询可用、失败不影响下一任务、结果摘要。
