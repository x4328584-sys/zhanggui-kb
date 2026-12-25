# load_reranker_model：线程安全模型复用

实现：`app/lm/reranker_utils.py`。

## 输入与输出

输入为 `RerankerConfig`，返回 `(tokenizer, model, device)`。由 `score_pairs` 在推理锁保护下调用；业务节点只调用 `score_pairs`，不直接持有模型实例。

## 流程

1. 将模型目录解析为项目根目录下的绝对本地路径，确认目录存在。
2. 解析实际设备和精度，以 `(绝对路径, 设备, 实际FP16)` 为缓存键。
3. 初始化锁覆盖缓存查询和模型构造；相同配置并发首次加载也只构造一次。
4. 校验 config.json、tokenizer.json、tokenizer_config.json、model.safetensors 存在且非空。
5. 本地加载 tokenizer 与 `AutoModelForSequenceClassification`；设置 `local_files_only=True`、`trust_remote_code=False`，模型另设置 `use_safetensors=True`。
6. 按实际精度加载权重，移动到目标设备并调用 `eval()`；成功后写入单条缓存。

缓存不包含 batch_size/max_length，调整这两项不会重载权重。更换模型目录、设备或实际精度会替换缓存，不无限积累旧模型。加载失败不写入不完整实例，下次可重新加载。每个 Python 进程有自己的缓存，多个服务进程不共享显存实例。

## 日志与验证

初始化锁等待与模型加载每 15 秒提示一次；INFO 记录实际设备、精度和生命周期，DEBUG 记录缓存命中。不记录模型输出、问题或正文。

mocked 模型工厂可检查并发首次构造次数、本地加载参数、批大小改变后的实例复用及失败不缓存。真实 GPU 验证由端到端 Rerank 测试完成，不能以 mocked 结果替代。
