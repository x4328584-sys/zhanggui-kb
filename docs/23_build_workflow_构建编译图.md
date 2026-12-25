> 2026-10-10 版本发布更新：入库节点现采用版本发布，工作流边仍为 node_item_name_recognition → node_import_milvus → END；失败ValueError阻止下游，成功局部合并版本号与自增ID。详见176/199。

# build_workflow：构建并编译 LangGraph

2026-10-11：图片节点的令牌桶改由 get_shared_image_limiter 获取，同进程同端点/凭据/模型跨编译图共享，取代下文旧版的“同图共享”。并发数由 ImageConfig.concurrency 传给图片节点，默认为 2。输入输出与图边不变；日志仍只报告节点是否启用。tests/check_main_graph.py、tests/check_web_service.py 的隔离测试配置已补充限流组标识，外部服务仍使用模拟。

最新终点采用严格 AutoID 入库：缺配置、无完整向量或任一步骤失败均抛 ValueError，图终止，不再以 pending_config 成功结束。成功返回回填整数 chunk_id 的 chunks，供后续扩展节点读取；顺序仍为主体节点 → node_import_milvus → END。最新验证见文档 186。

当前启用 item_config 时注册 `node_item_name_recognition → node_import_milvus → END`。独立入库节点接收同一 WorkflowState 与配置/输出目录，负责切片写入、过期片清理和最终备份。未启用主体识别时不注册该节点。日志记录构图完成；check_items.py 检查 Markdown/PDF 全图和新增终点顺序，check_state.py 检查原分流不变，见文档 176、179。

对应 `workflow.py` 中的 `build_workflow(...)`。

输入是输出目录、MinerU 运行选项和 API 配置，返回真实的 CompiledStateGraph。

本次新增可选 split_config。启用时注册 node_document_split → END，把此前直接通向 END 的读取、解析或图片节点连接到文档切分节点。图片和切分配置独立；不启用时保持之前路径。详见 65。

## 构图步骤

1. `StateGraph(WorkflowState)` 定义共享状态结构。
2. 注册 dispatch_task、read_markdown、parse_pdf 三个节点。
3. 用 `START → dispatch_task` 定义入口。
4. 用 `add_conditional_edges` 调用 route_document 选择文件分支。
5. 若提供 image_config，两条分支汇入 process_images，再到 END；否则分别连到 END。
6. `compile()` 返回可执行图。

```mermaid
flowchart LR
    A[START] --> B[dispatch_task]
    B -->|markdown| C[read_markdown]
    B -->|pdf| D[parse_pdf]
    C --> E[END]
    D --> E
```

PDF 运行配置使用 functools.partial 绑定到解析节点，密钥不放入状态或结果。构图和编译本身不会调用 MinerU，只有执行 PDF 分支时才解析。

编译图可以用 `invoke` 获取最终状态，也可以用 `stream(..., stream_mode="updates")` 查看各节点返回的字段更新。每份新文档传入新的初始状态。

新增的图片节点由 partial 绑定 settings 和同图共享的令牌桶；避开 LangGraph 的 config 保留名称。仍未添加检查点，不自动重复提交 PDF 解析任务；视觉模型请求内部对网络异常、429 和 5xx 有有限重试。

上图展示未启用图片时的兼容路径。启用后的图与说明见 `41_图片节点接入LangGraph.md` 和 `44_图片处理使用说明.md`。

依据：[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)，本机验证版本 1.2.11。


## 2026-10-09 关键日志补充

build_workflow 编译成功后记录图片节点和切分节点是否启用。不打印绑定参数或配置对象，避免凭据进入日志。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。

2026-10-09 图片节点导入统一为 `kb.import_process.node_md_img.node_md_img`，它是现有 process_images 函数的兼容别名。图节点名称、状态更新方式及执行顺序不变，供图片与切分的真实集成测试复用。


## 2026-10-09 主体识别节点接入

新增可选主体识别阶段，接在文档切分之后。图入口增加 item_config；命令行 --recognize-item 自动启用切分。状态增加主体名称/别名、主体和文档ID、向量信息、识别来源、存储状态、待补配置和结果路径。只返回局部字段更新，不修改输入。详见98号状态说明和102号使用说明。
