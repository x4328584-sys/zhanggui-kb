# TaskStore.snapshot

实现：`kb/web/task_utils.py`。

## 输入

task_id。

## 输出

独立dict：任务状态、已完成与运行节点、摘要、耗时；未知ID抛出KeyError。

## 流程

锁内深复制，内部monotonic时间转换成elapsed_seconds，不泄露可变内部列表。

## 日志

DEBUG查询编号、状态、完成数量，避免轮询刷INFO。

## 验证

修改快照不影响任务；HTTP查询未知任务返回404。
