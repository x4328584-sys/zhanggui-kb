# TaskStore.__init__

实现：`kb/web/task_utils.py`。

## 输入

无；每个FastAPI应用独立创建。

## 输出

独立内存字典和RLock。

## 流程

按照教程使用内存状态；不同app不共享任务。单进程、单worker；重启后历史任务不保留。

## 日志

由服务启动日志说明存储模式。

## 验证

接口测试中的独立app、未知任务404。
