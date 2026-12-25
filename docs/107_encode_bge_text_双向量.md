# encode_bge_text：Dense/Sparse双向量

输入主体和别名文本、配置对象。返回1024维float列表和token索引到权重的稀疏字典。

加载并复用本地模型；先计算token数量，超过BGE_M3_MAX_LENGTH则明确失败，不静默截断。编码开启return_dense、return_sparse，关闭ColBERT输出。检查一行输出、维度、非空、数值有限、正稀疏权重及合法索引。

Sparse是真实BGE-M3学习型词权重，使用Milvus IP索引；与可选API后端的服务端BM25不同。日志只记录维度、非零项、耗时，不记录文本和向量内容。

优化后作为兼容入口调用 encode_bge_texts([text], settings)，取 dense[0]、sparse[0]，继续返回原有二元组。新增调用优先使用批量入口；校验、原生类型转换、日志与缓存行为统一。Dense 原生归一化后校正 FP16 误差，Sparse 保持原权重。
