# ItemRecognitionConfig / load_item_config

实现位置：`kb/import_process/item_services.py`。

## 输入

环境变量 MILVUS_CHUNK_COLLECTION。

## 输出

默认 zhanggui_chunks_bge_m3_auto_v3。

## 流程

数据类默认和env缺省值统一；.env.example同步。现有显式v2配置不会被忽略，使用新节点会拒绝不兼容集合。实际.env只在真实验证通过后切换。

## 日志

沿用配置校验日志，不输出凭据。

## 验证

缺省值检查和实际配置项检查。
