# serialize_bge_vectors：原生类型与数值校验

输入 FlagEmbedding 的 dense_vecs、lexical_weights 和预期行数；输出 dense 嵌套列表、sparse 字典列表。Dense 用 NumPy 数组校验形状和数值类型，再用 tolist 转为 Python float。拒绝维度错误、非有限值、非单位向量；对原生归一化的 FP16 微小误差再校正。

当前 FlagEmbedding 返回稀疏字典，不返回 CSR 的 indices/data 数组。因此逐项 int(key)、float(value)，支持 np.int64、np.float32 和模型原生的数字字符串键。拒绝布尔值、浮点索引、负数、越界、转换后重复索引、空字典和非正/非有限权重。

np.int64 本身可哈希；转换解决的是 JSON 编码与接口兼容。JSON 对象的键会成为字符串，读回后如需整数索引应显式转换。

Sparse 保留学习型词权重，不做 L2 归一化。normalize_embeddings=True 不归一化 Sparse；强行归一化会改变原生检索评分。依据：[BGE 官方实现](https://bge-model.com/_modules/FlagEmbedding/finetune/embedder/encoder_only/m3/modeling.html)。

DEBUG 仅记录转换结果行数；外层编码入口负责错误日志。验证见 tests/check_bge_adapter.py 的数值、类型、序列化与原始稀疏权重检查。
