# inspect_search_collection：切片索引兼容检查

位置：`app/query_process/agent/nodes/node_search_embedding.py`。

## 输入与输出

输入为已有 Milvus SDK 客户端、`ItemRecognitionConfig` 和查询 Dense 向量维度。返回集合实际 Dense 指标字符串 `COSINE` 或 `IP`；不兼容时抛出异常。

## 流程

使用配置的切片集合名与超时调用 describe_collection，要求存在 pk、file_title、item_name、content、metadata、dense、sparse。检查 pk 是 INT64 主键、dense 是 FLOAT_VECTOR、sparse 是 SPARSE_FLOAT_VECTOR，以及 schema 中 Dense 维度等于查询维度。

通过 list_indexes 和 describe_index 读取实际索引，Dense 只接受 COSINE/IP，Sparse 必须为 IP。节点随后将实际指标传入搜索请求，避免将默认 COSINE 请求发往现有 IP 索引。不会创建集合、重建索引或修改旧数据。

项目 BGE-M3 Dense 编码采用单位化向量，所以已单位化的查询与库向量使用 IP 时与余弦相似度等价；该函数不逐条检查库存量向量是否已经单位化，外部导入数据仍需满足此前提。[Milvus 指标说明](https://milvus.io/docs/metric.md)

## 日志

生命周期由 `@log_step` 记录；INFO 展示集合名、维度与实际指标，IP 分支说明兼容现有索引。SDK 调用经过 `_sdk_operation` 保护，不输出 schema 全量内容、查询、向量或鉴权信息。

## 验证

构造只读客户端替身覆盖 COSINE/IP 两条成功分支，缺字段、错误主键、错误向量类型、维度不同、Sparse 非 IP 等失败分支。断言仅发生 describe/list 类调用，并确认请求构建得到相同 Dense 指标。离线检查不能替代实际集合连接验收。
