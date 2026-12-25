# _load_bge_model_cached：缓存构造与并发加载

输入规范化本地路径、设备、FP16；返回本地模型。只由带锁的 load_bge_model 调用，锁覆盖缓存查询和首次构造，避免 lru_cache 在并发首次未命中时重复执行构造。

同一进程、同一配置复用模型；配置改变允许重新加载，缓存最多保留一项。不同进程各有自己的实例，服务重启需要重新加载。路径转绝对路径，cuda 统一为 cuda:0，避免等价参数造成重复加载。

保留模型完整性、GPU 和本地加载限制；normalize_embeddings=True。构造阶段记录设备、FP16、开始/结束/失败和耗时，缓存命中在 DEBUG 记录。不记录输入文本和密钥。

验证：tests/check_bge_adapter.py 通过并发调用及构造计数验证只初始化一次，验证失败可重试；tests/check_bge_model.py 复验实际模型缓存命中。
