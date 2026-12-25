# run_main_graph.progress_callback / run_graph_task.progress

实现：`main_graph.py; kb/web/file_import_service.py`。

## 输入

新增可选progress_callback(node,phase)，phase为running/done。

## 输出

通知不携带正文、向量或节点完整状态。

## 流程

开始前通知首节点；updates完成节点后通知done和下一节点running；PDF/MD分支按路径选择。最终校验开始/完成使用verify_result，保存报告成功后才通知done。省略callback时原CLI行为不变。

## 日志

保留主图节点耗时、进度和15秒心跳。

## 验证

原主图4组回归通过；Web集成检查upload+6节点+verify顺序。
