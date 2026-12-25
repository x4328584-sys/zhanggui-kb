# LangGraph 迁移验收

本次已按用户要求完成四项工作：

1. 使用 `StateGraph(WorkflowState)` 定义工作流，WorkflowState 改为 TypedDict。
2. 注册任务分发、Markdown 读取和 PDF 解析三个节点。
3. 使用 `add_conditional_edges`，根据分发写入的 file_type 选择分支。
4. 调用 `compile()`，并由 `invoke()` 执行到 END。

代码入口在 `workflow.py`。构图逻辑见 `23_build_workflow_构建编译图.md`，路由逻辑见 `22_route_document_条件路由.md`。

## 语义变化

原先的可变 dataclass 与原地修改方式已替换。各节点读取共享逻辑状态，返回自己负责的字段更新；LangGraph 合并后交给下游。没有要求或测试不同节点使用相同的 Python 对象身份。

PDF 节点只更新正文和资源字段，原始 PDF 路径和类型由框架保留。API Key 不属于状态，切片和向量等字段仍待后续节点需要时再添加。

## 验证结果

- 本机 LangGraph 版本 1.2.11，已写入 requirements.txt。
- 原有 7 组节点回归检查和 5 组远程 API 检查通过。
- 新的 7 组 LangGraph 状态、分流和错误处理检查通过，共 19 组。
- 使用真实图的 stream 更新记录确认：Markdown 路径为 dispatch_task → read_markdown；PDF 路径为 dispatch_task → parse_pdf。
- 节点不会原地修改输入字典；图复用处理不同文件时状态不串用。
- 真实执行 `python main.py output/pdf/mineru_smoke.pdf --timeout 120` 成功，通过 compile/invoke 调用现有服务器 Basic 解析。
- 本次真实输出为 `outputs/pdf_e0nx2nka/document/markdown.md`，正文 368 字符；任务状态保存在 `outputs/pdf_e0nx2nka/job.json`。

本次只改变本机工作流编排和状态接口。MinerU Docker 部署、Basic 默认档位以及此前记录的 OCR 质量边界继续适用。

## 运行

```powershell
python main.py "资料/手册.pdf"
```

直接使用图：

```python
from workflow import build_workflow

graph = build_workflow()
result = graph.invoke({"source_path": "资料/制度.md"})
print(result["markdown"])
```
