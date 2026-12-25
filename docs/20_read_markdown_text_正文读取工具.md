# read_markdown_text：底层正文读取工具

对应 `nodes.py` 中 `read_markdown_text(file_path)`。

输入为本地 Markdown 路径，输出为非空正文字符串。该函数是文件读取工具，不是工作流节点，不创建 WorkflowState。

1. 调用 validate_source 检查文件存在、类型和大小。
2. 仅接受 md/markdown；拒绝 PDF。
3. 使用 utf-8-sig 读取，兼容 BOM，保留原始换行和内容。
4. 拒绝全空白正文，编码错误直接抛出。

原生 Markdown 节点和 PDF 解析节点都复用它来检查正文。返回有效字符串后，节点才返回对应字段更新，由 LangGraph 合并；工具函数不修改状态，也不创建额外的文档状态。
