# prepare_bundle：Milvus 安装包

输入目标 IPv4 地址、项目目录；输出 .local/install-milvus-console.txt。校验 IPv4，首次生成随机凭据和部署标识，重跑沿用同一份 .local/milvus-deployment.json。发现现有项目 MILVUS_TOKEN 与部署凭据不一致时拒绝覆盖。

读取版本固定的 Compose 与服务器安装器，生成 .env、user.yaml、credentials.json，整体 gzip+base64 封装并附 SHA256。校验和用于发现复制缺损，不是数字签名。服务器先校验再执行。命令含编码后的凭据，只保存在 .gitignore 排除的 .local，勿上传或把整个文件当日志公开。

本机只更新 MILVUS_URI、MILVUS_TOKEN，补齐默认库/集合；逐项断言其他 .env 值不变，不输出密钥。登录资料保存到 .local/milvus-login.txt。当前服务端状态仍为尚未执行。

INFO 记录开始、输出路径、耗时与尚未执行状态；ERROR 由 log_step 记录类型和位置。tests/check_milvus_deploy.py 验证沿用凭据、SHA256、安装器语法、拒绝覆盖和保持已有环境键。
