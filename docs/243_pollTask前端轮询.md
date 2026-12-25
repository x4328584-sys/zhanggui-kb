# pollTask

实现：`kb/web/import.html`。

## 输入

task_id。

## 输出

每2秒更新一个任务，完成/失败/404停止。

## 流程

同源fetch状态接口；用递归setTimeout避免请求重叠；临时网络失败继续轮询，未知或重启丢失任务提示失败。

## 日志

任务状态区域，不读取服务日志正文。

## 验证

processing接口可用性和终态测试。
