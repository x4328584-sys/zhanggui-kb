# verify_and_activate：远程验证与参数启用

实现 `tests/check_mongodb_connection.py`。输入待启用client.env及可选 `--activate-env`；默认只验证，不改项目配置。无本地数据库安装步骤。

流程：用PyMongo和有限超时连接远程URI → ping → 在独立 `_deployment_probe` 集合写入本次唯一UUID记录 → 回读 → finally删除本次记录 → 成功后可将原项目.env备份到.local私有目录，并仅替换三个MONGODB键。连接失败保留原.env，不输出URI或异常内容。

输出：PASS/FAIL和异常类型；启用成功需重启Web应用读取新参数。历史实际增删查还需通过Web集成验证；探针验证不声称业务节点已完成。

验证命令：`.venv/Scripts/python.exe -X utf8 tests/check_mongodb_connection.py --activate-env`。它是真实远程读写测试，只操作临时探针，不触及chat_history。
