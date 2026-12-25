# TaskStore.create

实现：`kb/web/task_utils.py`。

## 输入

task_id、filename。

## 输出

pending任务，含done_list/running_list/warnings及计时。

## 流程

验证编号并在锁内拒绝重复，初始化任务；不保存WorkflowState正文、向量或凭据。

## 日志

INFO任务编号及初始状态。

## 验证

同名多文件生成不同任务，状态查询成功。
