# chunk_collection_schema：切片集合结构

代码：`kb/import_process/chunk_storage.py`。输入 ItemRecognitionConfig，输出 SDK schema 和索引参数，不访问网络。

只支持 BGE-M3 的 1024 维向量。独立集合默认 `zhanggui_chunks_bge_m3_v1`，主键为手动生成的 id，不允许动态字段。每条保存 chunk_id、document_id、item_id、item_name、task_id、file_title、parent_title、source_path、content、metadata、dense、sparse。

模型名称、维度、商品名加换行加正文的配方、切片长度上限和评分方式写入集合描述指纹，避免将不兼容结果混入已有集合。Dense 使用 AUTOINDEX/IP，Sparse 使用 SPARSE_INVERTED_INDEX/IP，稀疏权重保持原生值。

函数不记录输入内容；由调用者记录阶段。离线验证字段、主键、维度、不同配置指纹及非法后端；真实验证由集合描述和混合搜索确认。

参考：[Milvus 稀疏向量说明](https://milvus.io/docs/sparse_vector.md)。
