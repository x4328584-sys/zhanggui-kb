# resolve_reranker_device：设备与精度选择

实现：`app/lm/reranker_utils.py`。

## 输入与输出

输入为已校验的 `RerankerConfig`；返回 `(device, use_fp16)`，例如 `("cuda:0", True)` 或 `("cpu", False)`。

## 流程

`auto` 根据 `torch.cuda.is_available()` 选择 CUDA 0 或 CPU。`cuda` 统一为 `cuda:0`；显式的 `cuda:N` 检查 CUDA 可用性及设备数量，不可用时抛错。CPU 始终使用 FP32，CUDA 按配置决定 FP16 或 FP32。

只检查运行环境，不加载模型、不修改状态。显式请求 GPU 失败时不静默切换 CPU，避免误把设备故障当作正常的慢速处理。

## 日志与验证

记录开始、实际设备、实际精度、结束及耗时。异常仅记录类型和代码位置。通过 mocked CUDA 可用性与设备数检查 auto 分支、CPU 精度、GPU 序号和不可用设备，不要求测试机器具备 GPU。
