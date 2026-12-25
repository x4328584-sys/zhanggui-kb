# Python 向量依赖安装

安装位置：项目 `.venv`，基于现有 Python 3.12.7 创建，不修改全局 Anaconda 包。

硬件检查：Windows、NVIDIA RTX 5060、8151 MiB 显存、驱动 581.15。使用 CUDA 12.8 构建的 PyTorch；截图中的 cu124 不适用于这张 Blackwell 显卡。

依赖清单：`requirements-embedding.txt`，包含 torch、torchvision、torchaudio、pymilvus[model]、FlagEmbedding 和 transformers。保留 transformers 4.x 以减少现有 BGE-M3 接口兼容风险，Milvus 客户端使用 2.6 系列。

项目当前安装命令：

```powershell
uv venv --python "D:\dev\software\anaconda3\python.exe" .venv
uv pip install --python .venv/Scripts/python.exe --torch-backend cu128 -r requirements.txt -r requirements-images.txt -r requirements-embedding.txt
```

后续运行项目时使用 `.venv/Scripts/python.exe`。包安装不等于已经下载 BGE-M3 模型权重，也不等于已部署 Milvus 服务端。

参考：[PyTorch Blackwell 支持说明](https://pytorch.org/blog/pytorch-2-7/)、[FlagEmbedding 包依赖](https://pypi.org/project/FlagEmbedding/)。

## 安装与验证结果

已安装 torch 2.11.0+cu128、torchvision 0.26.0+cu128、torchaudio 2.11.0+cu128、pymilvus 2.6.17、pymilvus-model 0.3.4、FlagEmbedding 1.4.2、transformers 4.57.6。

全部依赖导入成功，CUDA 12.8 可用，RTX 5060 的实际 FP16 矩阵运算通过。报告在 outputs/environment/embedding_environment.json。uv pip check 检查全部安装包的依赖关系兼容。

新环境回归发现 markdown-it-py 4.2.0 的 renderInlineAsText 忽略 text_special，导致带转义符号的图片 Alt 校验失败。requirements.txt 和 requirements-images.txt 固定到原项目已验证的 2.2.0，避免升级改变既有行为。
