# merge_documents：合并本地与网络候选

实现：`app/query_process/agent/nodes/node_rerank.py`。

## 输入与输出

输入为共享 `WorkflowState`。本地首选 `rrf_chunks`，仅在字段不存在时兼容 `retrieved_chunks`。网络优先读取当前 `retrieval_results.web_search` 分支，没有分支时读取 `web_search_docs`，兼容 `web_chunks`。

输出为独立文档字典列表，每项包含：

| 字段 | 本地文档 | 网络文档 |
| --- | --- | --- |
| text | 去首尾空白的 content | 去首尾空白的 snippet 或 content |
| title | file_title/title/item_name 中有效标题 | 同一标题选择规则 |
| doc_id、chunk_id | Milvus 主键，缺少 pk 时使用规范切片标识 | None |
| url | 空字符串 | HTTP/HTTPS 来源链接 |
| source | local | web |
| source_type | milvus | web |
| evidence_id | 保留已有值，否则用集合与主键构造 | 保留已有值，否则对链接与摘要组合计算 SHA256 |

原文、元数据、来源分数与版本字段保留在副本中。本地原 `chunk_id` 与主键不同时，保存到 `source_chunk_id`；本地 `content` 保留原文本，评分用 `text`。

## 流程

1. 验证输入集合、检索计划与分支结构。禁用 Web、失败或跳过的 Web 分支不读取旧网络候选；明确的空结果也不回退到旧字段。
2. 用已有 `parse_milvus_results` 解析直接字典、entity 包装和 Milvus Hit，过滤空正文。
3. 本地按集合与主键去重；同标识却存在正文、标题、主体或导入版本冲突时抛出 ValueError，避免悄悄覆盖证据。
4. 网络过滤空摘要、空链接、非法 URL 和非字典记录，按链接与摘要组合去重。同链接的不同摘要仍保留，本地和网络之间不按正文去重。
5. 深拷贝并补齐标准字段；返回本地在前、网络在后的候选列表，不改变传入状态。

## 日志及验证

INFO 记录来源输入数、Web 分支、有效数量、重复数、输出数与耗时；WARNING 仅记录跳过数量。日志不包含正文、链接或完整对象。

运行 `.venv/Scripts/python.exe -X utf8 tests/check_rerank.py`。覆盖异构输入、来源隔离、空结果、重复与冲突、URL 清洗、深拷贝和元数据保留。真实链路结果见 [验收记录](414_Rerank三阶段实现与验收.md)。
