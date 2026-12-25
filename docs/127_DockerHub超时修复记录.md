# Docker Hub 超时修复记录

用户截图显示：Docker服务、Compose版本和Compose语法检查均通过。在下载 minio/minio:RELEASE.2024-05-28T17-19-04Z 时，连接 registry-1.docker.io:443 报 i/o timeout；milvus、attu 显示 Interrupted。这是镜像仓库连接阶段失败，不能据此判断数据库代码或密码错误，也不能称为安装成功。

修改：数据库内部存储改用服务器此前已成功构建的项目MinIO镜像，pull_policy=never；采用独立容器、凭据和卷，不改图片服务。其他镜像逐项检查本地缓存并下载，增加有限重试与腾讯云内网来源。启动阶段 --pull never，避免重复触发下载。

更新安装包时沿用原deployment_id及密码，.env/user.yaml/credentials.json内容必须与服务器一致。修改服务器Compose前先备份旧文件。重跑不删除数据卷，不改变现有模型/图片服务。

执行方式：重新打开.local/install-milvus-console.txt并复制最新全部内容到同一台Ubuntu云终端。无需先删目录或重新生成密码。以SERVER INSTALLATION COMPLETE及后续公网联调为成功依据。若下一次仍失败，需查看具体镜像与来源报错，不能只反复重跑。

本次验证：9组部署离线检查通过，包含实际Docker Compose语法验证。重新生成安装命令前后比较部署ID、服务器.env/user.yaml/credentials.json逐字一致，根目录.env所有键值一致。服务器镜像下载和安装是否恢复，仍以用户执行修订命令后的结果为准。
