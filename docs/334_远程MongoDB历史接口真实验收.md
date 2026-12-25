# 远程 MongoDB 与历史接口真实验收

日期：2026-11-04。MongoDB仅运行在用户Linux服务器Docker中，地址1.13.161.254:27017。用户云终端回执显示容器healthy、应用鉴权读写删除PASS、匿名读取被拒绝PASS。

客户端先执行 `tests/check_mongodb_connection.py --activate-env`，真实鉴权和隔离探针写入/读取/删除全部通过；随后备份并更新项目.env中的MONGODB_URI、MONGODB_DATABASE、MONGODB_COLLECTION。本机只安装了PyMongo驱动，没有安装数据库。

`tests/check_query_history_remote.py` 的 run_checks 输入远程.env，使用独立随机会话；输出一组实际验收结果：HTTP非流式查询返回成功后，MongoDB中用户与助手两条历史均可读取，改写问题与主体正确回填，_id为真实ObjectId字符串；关闭客户端并创建新应用后历史保持；limit=1正常；DELETE只删除这次随机会话的2条记录，再次查询为空。

fixture_runner明确返回“接口持久化验证文本（非模型答案）”，验证接口和真实数据库，并不宣称完成LLM或真实检索业务。finally只清理该随机会话，不删除用户历史或集合。

日志：阶段开始/结束、任务ID、会话ID、条数、耗时；不输出凭据、正文或MongoURI。结果保存在 `.local/query_history_remote_check.log` 与 `outputs/query_history_remote_check`。自动检查不输出密码。

应用生命周期重建验证的是持久化，不包含服务器重启/容器恢复演练；容器restart策略和命名数据卷已配置。后续重新执行脚本仍使用新的独立测试会话。
