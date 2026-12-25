# download_bge：下载模型

代码：download_bge.py。输入模型目标目录，返回绝对路径。

使用 ModelScope 官方 snapshot_download 下载 BAAI/bge-m3 的 PyTorch 权重、Dense/Sparse/ColBERT 所需头部权重、配置和分词器；明确列出允许的文件，不下载重复 ONNX 权重和示意图。最多4个下载线程，可复用已下载文件。

完成后检查所需文件存在、非空，为每个文件生成字节数和 SHA-256 清单 download_manifest.json。日志记录开始、完成、耗时和异常；原始服务配置不进入日志。
