# route_document：条件边路由

对应 `workflow.py` 中的 `route_document(state)`。

读取分发节点写入的 file_type，返回 pdf 或 markdown 标签；StateGraph 的路径映射将其转换为实际节点名。

| 标签 | 下一节点 |
| --- | --- |
| pdf | parse_pdf |
| markdown | read_markdown |

未知或缺失类型明确报错，不默认走 PDF。路由函数只读状态，不修改任何字段，不执行解析工作。

它通过 `add_conditional_edges` 注册，确保一次处理只进入一个文件分支。


## 2026-10-09 关键日志补充

route_document 在验证 file_type 后以 INFO 记录 PDF 或 Markdown 条件分支。路由行为及返回值不变。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。
