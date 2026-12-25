# _chunk_key：切片身份判定

实现：`app/query_process/agent/nodes/node_rrf.py`，RRF 内部辅助函数。

## _chunk_key

输入一条文档字典，输出 `(collection_name, identifier)` 作为字典键。其中 identifier 优先取 pk，缺少时取 chunk_id；接受整数或非空字符串，不接受布尔值。NumPy 整数等 Integral 会转为 Python int。集合范围不得为非法类型或仅空白字符串。

不同集合相同 pk 不合并；不含集合名称的独立调用必须保证 ID 在其输入范围中唯一。字符串 ID 与整数 ID 不被擅自视为同一种身份，因为字符串主键与整数主键可能代表不同实体。

pk 是 Milvus 记录主键，源文档切片字符串编号仍是 chunk_id / source_chunk_id 的原有含义。真实检索输出没有 chunk_id 时，解析函数提供 pk 的兼容别名；有源编号时保留源编号，融合判断仍优先使用 pk，避免同一源编号的不同导入版本被错误归并。

同身份数据的字段合并见 [_merge_document](393_merge_document_同切片来源合并.md)，一致性判断见 [_check_same_document](397_check_same_document_同身份内容一致性.md)。

## 日志与验证

辅助函数不逐条记录内容或 ID；其输入数量、去重数量、失败类型/位置和耗时由 parse_milvus_results / weighted_rrf 的日志统一覆盖。

`.venv/Scripts/python.exe -X utf8 tests/check_rrf.py` 验证跨集合隔离、源编号与 pk 区分、跨路元数据合并、路内重复不刷分、冲突失败，以及输入与结果的深复制关系。
