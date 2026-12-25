# dispatch_task：任务分发节点

对应 `nodes.py` 中 `dispatch_task(state)`，注册名为 dispatch_task。

输入是 WorkflowState 状态快照。函数生成/校验 task_id 并检查 source_path，再返回 task_id、source_path、file_type 的字段更新：

```python
{"task_id": task_id, "source_path": absolute_path, "file_type": "pdf"}
```

LangGraph 将更新合并后，条件路由函数读取 file_type，决定进入 PDF 或 Markdown 节点。本函数不主动调用下一个节点。

- 接受 pdf、md、markdown，后缀不区分大小写。
- 缺少或无效 source_path 时明确报错。
- 不修改传入字典，不返回整个状态覆盖其他字段。
- 检查失败时不产生状态更新，也不继续下游。

底层检查由 validate_source 完成，详见对应说明。

2026-10-10：缺少 task_id 时生成 UUID；调用方提供时校验并原样保留，显式空值不自动覆盖。日志记录是否使用传入编号，不输出编号值。验证：tests/check_item_entry.py、tests/check_state.py。


## 2026-10-09 关键日志补充

dispatch_task 加入 @log_step：记录开始、完成、失败及耗时；输入验证后记录格式与字节数，不输出原状态。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。
