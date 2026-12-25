# TaskStore.change

实现：`kb/web/task_utils.py`。

## 输入

task_id；可选status、node/phase、warning、脱敏result。

## 输出

原子更新内部任务。

## 流程

pending→processing→completed/failed；上传失败可pending→failed；终态清空running_list并停止计时，错误消息固定，不传播异常原文。节点done去重，result深拷贝。

## 日志

INFO状态变化、节点、阶段；不记录警告正文和结果全文。

## 验证

成功终态、单任务失败隔离、失败后不伪报成功、进度列表。
