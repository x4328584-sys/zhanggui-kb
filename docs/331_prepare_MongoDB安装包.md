# prepare：准备服务器安装包

实现 `deploy/mongodb/prepare_bundle.py` 的 prepare。输入合法IPv4地址；输出 `.local/mongodb-deploy/服务器安装MongoDB.txt` 及待启用的client.env。不会运行Docker或安装数据库。

流程：首次随机生成并私有保存两个密码/部署ID，重跑沿用 → 读取Compose/初始化脚本/安装器 → 压缩编码并附SHA256完整性校验 → 输出只需标准库的云终端命令 → 生成应用账号远程URI，但不立即改项目.env。SHA256用于检测复制损坏，不声称编码是加密。

日志仅输出文件路径和准备状态，不输出凭据。验证：解析生成Python与内嵌安装器、校验包字段和Compose，重复生成凭据不变；只把命令粘贴到目标服务器终端。
