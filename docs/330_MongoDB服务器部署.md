# MongoDB 服务器 Docker 部署

仅在用户的 Linux 服务器安装数据库。本机项目只安装 requirements-web.txt 中的 PyMongo 驱动；没有本地 mongod、数据库容器或本地数据卷。

部署文件：`deploy/mongodb/compose.yaml`、`initialize.js`、`server_install.py`。使用 Docker Official Image `mongo:8.0`，首次下载优先腾讯云镜像源，失败尝试 Docker Hub；不修改 Docker 全局镜像配置。镜像行为参考 [Docker 官方镜像说明](https://github.com/docker-library/docs/blob/master/mongo/README.md)，系统要求参考 [MongoDB Docker 文档](https://www.mongodb.com/docs/manual/administration/install-community-docker/)。

执行流程：本机 prepare_bundle.py 生成私有安装命令 → 用户云终端粘贴执行 → 检查Docker/Compose/AVX/端口/磁盘 → 写入独立部署目录 → 下载镜像 → 启动和健康等待 → 应用账号读写验证 → 匿名访问拒绝验证。目录 `/home/ubuntu/zhanggui-mongodb`，容器 `zhanggui-mongodb`，端口27017，命名卷 `mongodb-data`（Compose项目前缀）。不停止原MinerU/MinIO/Milvus。

认证：独立随机管理密码和 `zhanggui_app` 应用密码，应用只拥有 zhanggui 数据库 readWrite 权限。云端.env权限600，目录700；命令文件含部署凭据，不能公开分享。云安全组只允许开发电脑所需来源访问27017。安装脚本不改云安全组或防火墙。

持久性：restart unless-stopped 自动重启；数据在命名卷中；重复执行相同安装包复用凭据与数据。已有目录标记不符、文件内容冲突或端口占用时失败，不删除数据或覆盖其他部署。初始化账户脚本仅在空数据卷执行。

当前生成的连接目标是1.13.161.254。安装成功后运行 `.venv/Scripts/python.exe -X utf8 tests/check_mongodb_connection.py --activate-env`，真实连接通过才备份并更新项目.env；随后重启Web服务。服务器端成功不能代替客户端连通性验证。

日志：阶段开始、15秒等待进度、完成、健康状态、验证结果；失败仅类型/位置，不打印凭据。客户端与安装命令准备说明见331–333。
