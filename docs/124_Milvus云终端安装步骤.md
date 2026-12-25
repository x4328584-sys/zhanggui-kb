# Milvus 云终端安装步骤

当前状态（2026-10-10）：用户已执行修订命令，服务器安装成功，公网连接与双向量写入/检索也已通过。以下步骤保留作为部署手册，不需要再次执行。实际记录见128_Milvus与Attu实际验收.md。

目标：129.211.164.73，Ubuntu。用户选择在腾讯云终端自行粘贴命令；未建立 SSH 连接。

1. 打开本项目 `.local/install-milvus-console.txt`，完整复制全部内容。
2. 在129.211.164.73对应实例的腾讯云终端粘贴并回车。不要在本机Windows PowerShell执行。
3. 等待镜像下载及容器健康检查。每15秒会有阶段进度，首次下载可能较久。
4. 只有看到 `SERVER INSTALLATION COMPLETE`，且鉴权/匿名拒绝/Attu检查显示PASS，才表示服务器内部安装验收成功。若失败，保留末尾错误和阶段输出，不要删数据卷重装。
5. 腾讯云安全组允许开发机IP访问TCP19530和3000。无需新增9000/9001/2379/9091公网规则；既有图片MinIO规则保留。

登录地址：`http://129.211.164.73:3000`。Attu中数据库地址使用`milvus:19530`；用户名root、随机密码见 `.local/milvus-login.txt`。配置数据库default。不要把登录文件或安装包公开上传。

本机API地址已设为`http://129.211.164.73:19530`，token保存在根.env，与安装包一致。原LLM、MinerU、图片MinIO密钥不变。安装完成后运行：

```powershell
.venv/Scripts/python.exe tests/check_milvus_live.py --write-test
```

这会验证公网REST、SDK、1024维Dense与Sparse检索、两次upsert只保留一条记录，并清理本次专用临时集合。随后可运行主体识别节点做真实业务入库。

持久化路径为Docker命名卷，服务配置位于`/home/ubuntu/zhanggui-milvus`。重启服务可用 `sudo docker compose --project-directory /home/ubuntu/zhanggui-milvus --env-file /home/ubuntu/zhanggui-milvus/.env -f /home/ubuntu/zhanggui-milvus/compose.yaml up -d`。不使用`down -v`，它会删除数据卷。

当前证据：6组离线检查通过、Compose真实语法检查通过，新IP的MinerU和图片MinIO健康HTTP200；Milvus服务器安装及公网向量联调仍待用户执行命令后验证。

后续用户执行证据：首次安装因Docker Hub下载MinIO超时而失败。已生成修订包，复用本机MinIO镜像，其他镜像串行重试并尝试腾讯云内网源。请重新复制最新安装命令，不删除旧目录或数据卷；详见127_DockerHub超时修复记录.md。

本机 Docker Registry manifest 查询未能完成，因此没有把镜像拉取称为通过；镜像来自上方固定官方发布，服务器安装阶段会实际拉取并检查退出状态。若网络无法访问官方镜像仓库，该阶段明确失败，需要根据服务器网络情况处理，不能跳过拉取就宣布完成。
