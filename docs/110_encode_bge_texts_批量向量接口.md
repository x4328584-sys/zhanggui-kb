# encode_bge_texts：批量向量接口

输入非空 list[str] 和 ItemRecognitionConfig。空列表、非列表、空白项或非字符串项在加载模型前失败。全批先检查 token 长度，超限明确失败，不静默截断；再按 BGE_M3_BATCH_SIZE 编码，保持输入顺序。

返回 BGEVectorResult：`{"dense": [[...], ...], "sparse": [{整数索引: 浮点权重}, ...]}`。可以使用 result["dense"][0]、result["sparse"][0] 获取首条向量。一次编码同时生成两个结果，不重复推理。不修改输入列表。

加载和推理受同一把可重入锁保护。INFO 记录开始、每批完成数量、向量维度、稀疏非零项和耗时；WARNING 记录超长项序号；ERROR 记录错误类型与代码位置，不输出文本、向量或凭据。

验证：tests/check_bge_adapter.py 测输入边界、批次顺序、部分失败不返回结果、序列化；tests/check_bge_model.py 测真实 GPU 批量推理。
