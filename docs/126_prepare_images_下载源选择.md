# prepare_images：本次服务器镜像准备

无输入，无返回值，内部调用 ensure_image。首先要求本机存在此前已构建的 zhanggui-minio:community-7aac2a2；复用镜像内容启动独立数据库存储容器，使用独立凭据和数据卷，不共用图片数据、不操作现有图片MinIO容器。健康探针改用该镜像已有的Python标准库，不依赖不存在的curl。

etcd固定 quay.io/coreos/etcd:v3.5.25，最多3次。Milvus/Attu固定原版本，依次尝试腾讯云内网镜像源、Docker Hub原来源、腾讯云内网源。下载后打回Compose中的目标名称；启动时 --pull never，避免重新联系已超时的Hub。

腾讯云内网源依据[腾讯云软件源说明](https://cloud.tencent.com/document/api/213/8623)。本项目之前的Go构建也使用此源；当前Milvus/Attu标签能否通过该源获取，必须由服务器实际下载验证，不承诺全部缓存命中。不会修改/etc/docker/daemon.json或重启Docker，不影响当前其他容器。

日志由 ensure_image/run_command 覆盖。本机检查仅验证来源顺序与Compose，不代表云端网络已恢复。
