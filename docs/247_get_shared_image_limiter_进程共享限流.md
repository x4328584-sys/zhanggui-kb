# get_shared_image_limiter：进程共享图片接口限流

输入：ImageConfig 的接口根地址、API Key、模型名称及 RPM；输出：线程安全 TokenBucket。

以去除结尾斜杠的接口地址、凭据 SHA256 和模型名称区分限流组；注册表加锁，首次创建，后续编译图和直接调用图片节点均复用。每个请求及其重试仍在 summarize_image 中获取令牌。容量为 1，不在启动时突发多个请求。

同组不同 RPM 拒绝运行，修改 RPM 后需重启服务，避免通过重新编译图重置配额。不同模型额度可能由提供方合并计算；此限流只覆盖单进程同模型，不代替提供方的 TPM、账户级或多进程配额控制。当前 Web 为单进程。

日志：DEBUG 仅记录创建事件，不记录凭据或注册表键。

验证：tests/check_image_concurrency.py 检查并发获取同一实例、组间隔离、配置冲突以及实际多个线程争用桶时的请求间隔；tests/check_images.py 检查重试也消费令牌。
