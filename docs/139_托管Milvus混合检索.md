> 2026-10-10 版本发布更新：托管 hybrid_search 将本实例配置传给底层 version_settings，确保切片集合使用相同版本表。原始 SDK 不带此过滤。验证Manager真实查询仅返回已发布35片。详见196/199。

# 托管Milvus混合检索

对应：`MilvusClientManager.hybrid_search`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

reqs，及可选 collection_name、ranker_weights、norm_score、limit、output_fields、search_params。

## 输出

返回嵌套结果或 None；参数或配置错误抛 ValueError。

## 流程

在管理器 RLock 内校验参数并获取共享连接，未提供集合名时使用 MILVUS_COLLECTION。连接或服务失败返回 None，配置缺失/改变不隐瞒。调用通用融合函数执行查询，超时复用 ITEM_TIMEOUT。锁保证托管查询与 close 互斥，也使同一管理器的托管查询串行执行；适合当前测试及节点调用，未实现并行查询连接池。

## 日志

托管调用、连接获取和 SDK 检索分别有生命周期日志；不记录请求正文。

## 验证

离线测试连接失败不缓存、关闭与查询互斥；真实测试普通检索、精确过滤和无命中。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

