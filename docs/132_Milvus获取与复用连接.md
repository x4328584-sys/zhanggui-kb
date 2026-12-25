# Milvus获取与复用连接

对应：`MilvusClientManager.get_client`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

可选参数 settings、管理器配置或当前进程环境变量，按此顺序取配置。逐片入库传入当前节点配置，但仍使用同一全局管理器；已有连接的地址、鉴权、数据库或超时改变时拒绝静默复用，须先关闭。不会将传入凭据记录到日志。原有无参调用保持兼容；单例、并发与配置变更验证见 check_milvus_client.py，真实逐片入库也核对实例复用。

## 输出

同一个原生 MilvusClient；缺少地址或连接配置改变抛 ValueError；连接错误继续抛出，由托管搜索转换为 None。

## 流程

在 RLock 内读取配置，校验地址是否配置，以地址、token、数据库和超时识别连接。首次连接成功才缓存。失败不缓存，后续调用可重试。已有连接且配置改变时要求先 close，避免静默复用旧服务器或旧账号。

## 日志

INFO 开始/连接成功/完成/耗时，DEBUG 缓存复用，长等待每 15 秒提示，ERROR 仅类型及代码位置。

## 验证

离线测试：8 个并发调用只构造一次；连接失败后再次成功；token 改变被拒绝；关闭后可重建。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

