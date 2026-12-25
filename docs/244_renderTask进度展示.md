# renderTask

实现：`kb/web/import.html`。

## 输入

task_id和脱敏状态响应。

## 输出

每个文件独立任务行、进度条和可展开阶段列表。

## 流程

节点名映射中文；区分pending/processing/completed/failed；textContent渲染所有动态值，避免文件名或错误文本被当HTML执行。

## 日志

页面展示完成/运行中列表、警告、耗时和切片数。

## 验证

三接口状态结构一致；真实主图替身端到端进度顺序。
