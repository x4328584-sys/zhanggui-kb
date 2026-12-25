# MilvusClientManager初始化

对应：`MilvusClientManager.__init__`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

可选 ItemRecognitionConfig；不传则首次使用时调用现有 load_item_config。

## 输出

只初始化连接槽、配置身份槽和 RLock，不连接服务器。

## 流程

每个显式创建的管理器独立持有一个连接，便于测试隔离；生产业务使用模块提供的全局 milvus_client。可显式传配置用于专用连接；全局实例读取应用入口加载的环境变量。

## 日志

初始化不记录配置对象、不输出日志；连接阶段另有生命周期日志。

## 验证

离线测试在构造后才替换 SDK 工厂，证明构造期间无网络连接；8 线程初始化测试使用同一管理器。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

