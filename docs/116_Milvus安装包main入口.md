# 安装包 main 入口

文件 deploy/milvus/prepare_console_bundle.py。解析必填 --server-ip，启用 outputs/deployment 日志，调用 prepare_bundle，仅打印命令文件位置，不打印凭据。失败退出不代表完成安装。

本机使用 `.venv/Scripts/python.exe deploy/milvus/prepare_console_bundle.py --server-ip 129.211.164.73`。生成后需要用户在服务器云终端完整粘贴命令。tests/check_milvus_deploy.py 验证生成内容；服务器和公网状态需要后续分别检查。
