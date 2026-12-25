# node_item_name_recognition

2026-10-10 增加切片增强：第 5 阶段将名称回填后的 chunks 交给 `vectorize_document_chunks`，按“商品名 + 换行 + content”生成每片双向量，再执行主体向量生成和主体记录入库。切片写入已从本函数移至独立 `node_import_milvus` 节点，由工作流下一条边调用，避免重复写入。直接调用本函数仅完成本阶段；完整执行需调用工作流。向量状态与备份仍在本函数输出，切片入库与旧片清理状态由下一节点返回。说明见文档 160、176；编排验证见 `tests/check_item_entry.py`、`tests/check_items.py`。

代码：`kb/import_process/node_item_name_recognition.py`。

输入为 ImportGraphState（WorkflowState 的同类型别名），必须包含 chunks、file_title、task_id。每片须有非空 content 与唯一 chunk_id。source_path 可选；有路径时保留既有按路径幂等算法，无路径时根据 task_id 建立文档标识。

按六个核心阶段串联：提取输入 → 构建前 K 片上下文 → 大模型识别 → 回填主体与任务信息 → 生成向量 → 存入 Milvus。最后独立保存本地 JSON 备份。返回局部更新给 StateGraph，由图合并成完整状态，不原地修改输入。

返回 item_name、task_id、深复制后的 chunks、主体/文档 ID、别名、双路向量、存储状态及备份路径。每片顶层均新增 item_name 和 task_id；原正文、标题、位置及其他嵌套元数据保留。任务编号同时写入 Milvus metadata，不进入模型上下文。

缺配置标记 pending_config；向量或入库失败标记 failed 并保留识别结果；仅服务端确认写入才标记 stored。输入不合格在网络请求前报错，备份失败抛异常而不返回成功更新。日志有 1/6～6/6 阶段、跳过原因、结果数量、维度、状态、路径、耗时及异常类型/位置，不打印正文、模型响应、任务编号值、凭据或向量。

多主体识别、商品属性提取、其他向量库存储仅保留扩展边界，本次未实现。当前入库沿用既有 REST upsert 接口，不对待入库字段预先做过滤表达式转义。

本地 BGE 后端调用 encode_bge_texts([主体及别名], settings)，从结果 dense[0]、sparse[0] 写入 item_dense_vector、item_sparse_vector；item_sparse 标记 bge_m3 和 generated=True，即使缺 Milvus 地址，已生成向量仍保存到本地 JSON。可选 API 后端只有实际 Dense，Sparse 由服务端 BM25 生成，未伪造其数值。

本地向量全部为 Python int/float/list/dict，可直接供 JSON 备份与 REST 写入。tests/check_bge_adapter.py 覆盖新格式读取、状态不变、备份、待配置/失败/模拟成功分支。

直接调用示例（应用入口先加载 .env）：

```python
from state import ImportGraphState
from kb.import_process.node_item_name_recognition import node_item_name_recognition

state = ImportGraphState(
    task_id="import-001",
    file_title="设备说明",
    chunks=[{"chunk_id": "c1", "content": "设备A的配置说明"}],
)
update = node_item_name_recognition(state)
updated_state = {**state, **update}  # 直接调用时合并；LangGraph 内自动合并
```

无来源路径时，同文档重试必须沿用 task_id，不同文档必须使用不同任务编号。完整文件导入仍要求 source_path，分发节点自动生成缺少的 task_id。

2026-10-10 验证：check_item_entry.py 5 组、check_items.py 11 组、check_bge_adapter.py 8 组、check_state.py 7 组，合计 31 组通过。使用项目 .venv。外部模型及数据库本次采用模拟响应；实际 LangGraph、局部合并、回填和备份均经检查，未重新执行远端全链路调用。
