# run_initial_nodes：编译并执行工作流

对应 `workflow.py` 中的 `run_initial_nodes(...)`，已从 nodes.py 移至工作流模块。

输入是 WorkflowState 字典，以及输出目录、解析档位和服务器配置；返回 LangGraph 合并后的最终状态字典。

新增可选参数 image_config，传给 build_workflow。配置存在时追加图片节点，否则维持原流程；函数仍是统一的 compile/invoke 入口。视觉模型及 MinIO 密钥不放入状态。

继续新增 split_config，用于启用文档切分；有图片处理时切分接在图片节点之后，否则接在读取/解析节点之后。不提供这两个配置时旧调用行为保持不变。

步骤只有两项：

1. 调用 build_workflow 注册节点、条件边并 compile。
2. 调用编译图的 invoke(state)，执行直到 END。

这里不再用普通 if/else 手动串联节点，分支选择由图中的条件边决定。节点仅返回字段更新，框架保留其余字段，不依赖 Python 对象身份。

```python
from workflow import run_initial_nodes

result = run_initial_nodes({"source_path": "资料/制度.md"})
print(result["markdown"])
```

若需要重复使用同一编译图或观察流式节点更新，可直接使用 build_workflow 返回的对象。当前流程没有配置持久化检查点，失败不自动恢复或重复执行。


## 2026-10-09 关键日志补充

run_initial_nodes 加入 @log_step：创建本次统一运行编号，记录全流程开始、完成、失败和总耗时，并在结束时恢复日志上下文。

统一日志配置与测试方法见 `72_关键节点日志与测试用法.md`；回归验证覆盖原节点行为与日志行为。


## 2026-10-09 主体识别节点接入

新增可选主体识别阶段，接在文档切分之后。图入口增加 item_config；命令行 --recognize-item 自动启用切分。状态增加主体名称/别名、主体和文档ID、向量信息、识别来源、存储状态、待补配置和结果路径。只返回局部字段更新，不修改输入。详见98号状态说明和102号使用说明。
