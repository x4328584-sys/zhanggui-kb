> 2026-10-10 版本发布更新：原生SDK用于建表/插入/回读等管理操作；直接调用其search/query不会自动过滤版本。业务切片检索必须通过项目milvus_client.hybrid_search；否则会看到未发布候选和退役数据。

# 获取全局Milvus原生实例

对应：`get_milvus_client`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

无参数；全局管理器读取入口加载的配置。

## 输出

全局管理器持有的原生 SDK MilvusClient。

## 流程

转发至 milvus_client.get_client()；多处 import 和多次调用得到同一 SDK 对象。只需要混合检索时优先使用管理器的方法；不要在节点中关闭共享客户端或对它切换数据库。

## 日志

由 get_client 输出日志。

## 验证

离线与真实测试均使用 is 检查两次获取为同一对象。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

