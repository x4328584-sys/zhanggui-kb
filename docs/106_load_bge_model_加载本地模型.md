# load_bge_model：加载本地模型

输入本地路径、设备字符串及FP16开关；返回FlagEmbedding BGEM3FlagModel。

加载前检查分词器、主权重及两个向量头，缺失直接失败，防止模型库随机初始化缺失头部。GPU模式检查CUDA可用性和设备序号。使用local_files_only=True、trust_remote_code=False，不读取远程模型代码。采用单实例缓存，正常节点调用由推理锁串行保护，避免重复占用显存。

日志记录开始、耗时、设备和FP16；真实验证见tests/check_bge_model.py。

优化后入口本身持有可重入锁，再调用 _load_bge_model_cached；直接并发调用入口也不会重复首次初始化。路径、cuda 设备别名统一后作为缓存键。cache_info() 保留只读缓存统计。缓存是同进程同配置复用，不承诺跨进程或配置变更后只加载一次。
