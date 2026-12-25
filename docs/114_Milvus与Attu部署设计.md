# Milvus 与 Attu 部署设计

目标服务器：129.211.164.73。采用 Milvus 2.6.17 单机版、Attu 2.6.3、etcd 3.5.25；数据库MinIO复用服务器已构建的zhanggui-minio:community-7aac2a2镜像，版本固定且数据独立。匹配当前 PyMilvus 2.6 系列和 REST v2 代码；截图中的 Python 3.8、Milvus 2.4.11 仅作为部署思路参考，不降级本机 Python 3.12 和既有模型环境。服务器安装入口只需系统 Python3 标准库。

独立 Compose 项目名 zhanggui-milvus；目录 /home/ubuntu/zhanggui-milvus。etcd、数据库对象存储、Milvus 数据各自使用命名卷，重复启动保留数据。既有图片 MinIO 与 MinerU 不删除、不重建。

端口：19530 为带鉴权的 Milvus API，3000 为 Attu。数据库内部 MinIO 不映射宿主机 9000/9001，etcd 不映射 2379；9091 健康端口仅绑定本机回环地址。Attu 使用 Docker 内部 milvus:19530 连接数据库。公网安全组需允许开发机来源访问 TCP 19530、3000；安装包不改云安全组。

首次部署生成随机 root 管理密码和独立对象存储凭据，固定写入 Milvus user.yaml。不是默认 Milvus/minioadmin 密码。当前项目 .env 配置该独立数据库的 root token，登录资料放在 .local/milvus-login.txt；后续多用户生产使用可另行建立受限角色，本次没有实现租户权限节点。

四个服务设 restart: unless-stopped、健康检查和 Docker 日志轮转。Milvus 内存上限12 GiB，etcd1 GiB、存储2 GiB、Attu1 GiB。限额不代表预留资源；32 GiB 主机上原 MinerU 最大24 GiB、图片MinIO最大4 GiB，不能保证全部服务同时满负荷。安装检查至少8 GiB可用内存和15 GiB磁盘，不会自动停止旧服务；大 PDF 解析和大批入库应错峰。

来源：[Milvus 2.6.17 发布](https://github.com/milvus-io/milvus/releases/tag/v2.6.17)、[官方 Compose](https://github.com/milvus-io/milvus/blob/v2.6.17/deployments/docker/standalone/docker-compose.yml)、[认证配置](https://github.com/milvus-io/milvus/blob/v2.6.17/configs/milvus.yaml)、[Attu 2.6.3](https://github.com/zilliztech/attu/tree/v2.6.3)。镜像启动参考官方 Compose，模型计算仍在本机 GPU。

验证：tests/check_milvus_deploy.py 检查配置及部署包。服务器脚本验证容器健康、带凭据 REST、匿名拒绝及 Attu 页面；公网验收由 tests/check_milvus_live.py 完成。生成文件不等于安装成功。
