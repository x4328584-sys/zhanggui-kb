# GET /status/{task_id} — get_task_progress

实现：`kb/web/file_import_service.py`。

## 输入

/upload返回的task_id。

## 输出

code/task_id/status/done_list/running_list，附filename/warnings/error/result/elapsed_seconds；不存在404。

## 流程

调用TaskStore.snapshot；不返回完整WorkflowState、密钥、向量、图片数据、模型响应或签名URL。result只含切片数和集合名。

## 日志

DEBUG查询，状态变化本身由TaskStore记录INFO。

## 验证

processing轮询、completed和failed、404、快照复制和隐私测试。
