# Milvus关闭连接

对应：`MilvusClientManager.close`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

当前管理器，可处于未连接或已连接状态。

## 输出

无返回值；成功后清空连接与身份缓存，下一次使用重新连接。

## 流程

持有与托管搜索相同的锁，等待搜索结束后关闭。未连接和重复调用均安全。若 SDK 关闭失败则保留引用并抛错，允许调用者重试。裸 SDK 使用者需自行保证不与 close 并发；应用退出时显式调用全局实例 close。

## 日志

开始、关闭完成、耗时；SDK 关闭异常只记录类型与位置。

## 验证

离线测试两次 close 仅调用一次 SDK close；并发搜索未结束时 close 不执行；关闭后下一次请求重新创建。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

