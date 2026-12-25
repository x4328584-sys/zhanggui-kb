# Docker CPU 服务部署逻辑

对应文件：`deploy/Dockerfile`、`deploy/compose.yaml`。

## 目标

单独部署 CPU 版 PDF 解析服务。当前掌柜专用云实例的连接方式、端口与启动步骤见[云服务器重建与验收](云服务器重建与验收.md)。

## 镜像与模型

- 固定安装 MinerU `4.0.11`、docvortex `0.5.16` 和 Python 3.12。2026 年 12 月 14 日实际部署中，默认解析到 docvortex 0.8.9 时健康检查通过，但 PDF 作业因 private_ranges 参数类型不符失败。构建时检查 docvortex.image 可导入，部署后使用 deploy/recovery/verify.py --pdf 验证实际解析和下载。日志只输出核验结果和异常位置。
- 服务器位于腾讯云，系统包和 Python 包使用腾讯云镜像源；基础 Python 镜像可先从 `mirror.ccs.tencentyun.com/library/python:3.12-slim-bookworm` 拉取并标记为 `python:3.12-slim-bookworm`，避免 Docker Hub 连接超时。
- 使用 CPU 的 ONNX 小模型、`basic` 档位，不下载 Standard 所需的 VLM 权重。
- 基础包可能包含 VLM 的运行库，但本部署不启动视觉大模型。
- 镜像构建与模型下载分离，模型保存在宿主机 `data/models`，重建容器不必重新下载。

## 运行限制

- 一次处理 1 个解析任务；最多使用 6 核、24 GiB 内存，给系统预留资源。
- ONNX 主线程数 4，辅助线程 1；PDF 渲染线程 2。
- 容器异常退出或主机重启后自动恢复运行。
- 日志轮转，避免日志无限占满磁盘。

## 连接关系

本机项目 → `http://118.195.139.112:8000` → Docker MinerU API。

部署配置已改为 `0.0.0.0:8000:8000`，保留随机 API Key。密钥只存本机和服务器的 `.env`，不写入说明文档或示例配置。云安全组建议仅允许调用端公网 IP 访问 8000。用户已在云控制台应用修改，公网 API 直连验收通过，详见 `26_MinerU_API直连验收.md`；本次切换没有通过 SSH 修改服务器。

## 操作顺序

在服务器部署目录运行：

```bash
sudo docker compose build
sudo docker compose run --rm --no-deps mineru mineru-kit models download --tier basic --small-backend onnx --source modelscope
sudo docker compose run --rm --no-deps mineru mineru-kit models verify --tier basic --small-backend onnx
sudo docker compose up -d
```

任务和上传文件的索引属于 MinerU 进程内状态，重启不能保证继续旧任务；客户端会保存任务编号和已下载结果，失败时明确报告。

依据：[MinerU 档位说明](https://opendatalab.github.io/MinerU/zh/usage/tiers/)、[V1 API](https://opendatalab.github.io/MinerU/zh/usage/http_api/)。实际安装与联调结果见 `19_部署与真实验收结果.md`。
