# MinIO 社区版 Docker 构建与运行

对应 deploy/minio/Dockerfile、compose.yaml、.dockerignore。

官方社区仓库已归档且停止维护，社区版改为源码分发。本次按用户指定的社区版，固定官方提交 `7aac2a2c5b7c882e68c1ce017d8256be2feea27f` 构建，不使用第三方打包镜像，也不切换为商业 AIStor。

源码出处：[官方仓库](https://github.com/minio/minio)、[固定提交](https://github.com/minio/minio/commit/7aac2a2c5b7c882e68c1ce017d8256be2feea27f)。归档状态意味着后续维护需要单独规划，本次不宣称社区版仍有上游更新。

构建阶段使用 Go 1.27.2，满足源码要求的 Go 1.24 及以上版本，限制编译并行数 2 和 Go 内存目标 2 GiB，启用标准模块校验；国内模块代理不可用时可回退官方代理。最终运行镜像使用服务器已有的 Python 3.12 基础镜像，包含 MinIO 程序、AGPL 许可证和初始化所需 SDK，不包含 Go 编译器和项目密钥。构建基础镜像标签参考 [Docker 官方镜像定义](https://github.com/docker-library/official-images/blob/master/library/golang)。

独立 Compose 项目及容器为 zhanggui-minio，不重建 MinerU。数据使用 Docker named volume 持久化，容器以 UID 10001 运行，最多 2 核、4 GiB 内存，自动重启并轮转日志。

S3 API 使用 9000，Web 控制台使用 9001。云安全组建议只放行调用电脑的公网 IP；部署脚本不会修改云安全组。无须调整已有 MinerU 8000 端口。

服务器目标目录为 `/home/ubuntu/zhanggui-minio`。用户已通过云控制台完成源码构建、容器启动和初始化；本机随后通过公网健康检查及应用账户上传、签名读取和删除实测。最终部署验收见 `52_MinIO服务器实际验收.md`。
