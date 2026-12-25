# ImageConfig 与 load_image_config

2026-10-11：新增 `concurrency`，读取 `VL_CONCURRENCY`，默认 2，仅允许 1–3 的整数；1 用于串行对照。非法值抛出 ValueError。配置不写入 WorkflowState，也不在日志打印配置对象。验证见 tests/check_image_concurrency.py。

对应 `image_processing.py` 的配置数据类及配置读取函数。

`load_image_config` 从环境变量（测试时可传字典）读取视觉模型和 MinIO 配置，一次性列出全部缺少字段，再检查 URL、桶名、限流、超时、次数和对象前缀。返回不可变的 ImageConfig，密钥字段不参与 repr，也不进入 WorkflowState。

必要字段：VL_BASE_URL、VL_API_KEY、VL_MODEL、MINIO_ENDPOINT、MINIO_ACCESS_KEY、MINIO_SECRET_KEY、MINIO_BUCKET、MINIO_PUBLIC_BASE_URL。

兼容用户现有配置：VL_BASE_URL 为空时读取 OPENAI_API_BASE，VL_API_KEY 为空时读取 OPENAI_API_KEY。VL 专用非空值优先；不会修改传入的配置字典。VL_MODEL 仍单独指定，不能用文本模型 LLM_DEFAULT_MODEL 替代。

2026-10-10：当前 .env 与 .env.example 的 VL_MODEL 已改为 qwen3-vl-plus，读取函数无需修改。原 qwen3-vl-flash 在现有接口返回 model_not_found，新模型已完成 20 张图片的真实测试。正式配置变更仅替换该配置项，并验证其余配置不变及 load_image_config() 实际读到新模型；后续新启动的程序自动生效。

新增 temperature：优先 VL_TEMPERATURE，其次 LLM_DEFAULT_TEMPERATURE，默认 0.1，必须在 [0, 2) 范围内。LLM_DEFAULT_MODEL 仅保存供以后使用，本次未新增文本模型调用。

MINIO_ENDPOINT 是 S3 API 地址，不是控制台地址；MINIO_PUBLIC_BASE_URL 是包含桶路径或等效代理路径的图片访问前缀，不包含对象名。程序不会自动创建桶或修改桶访问策略。公开地址或经过鉴权的网关需要由部署方配置；程序构造 URL，不假定其已经可匿名访问。

默认每分钟 30 次请求，单次读取超时 60 秒，最多 3 次尝试，图片不超过 20 MiB。VL_BASE_URL 填写兼容接口根地址，程序追加 `/chat/completions`。

MinIO 访问模式：MINIO_URL_MODE 支持 public 或 presigned。兼容旧配置时默认 public；本次服务器部署显式选择 presigned，保持桶私有。MINIO_URL_EXPIRY_DAYS 为 1–7 天，默认 7 天。presigned 链接使用 MINIO_ENDPOINT 签名，因此这个端点必须能被图片查看方访问。
