# Milvus混合检索真实检查

对应：`tests/check_milvus_hybrid_live.py::check_hybrid`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

已入库主体节点的 chunks.json 备份路径；项目 .env 已由 main 加载。

## 输出

脱敏检查结果字典。

## 流程

读取已存的 Dense/Sparse 与文档主键；确认状态 stored；检查共享实例身份；普通加权检索、按文档主键精确过滤、随机不存在主键的无命中查询；分别验证 norm_score=True/False、item_name 输出。finally 关闭全局连接。不调用模型、不新增/改写/删除远端记录。返回 input_backup_unchanged 校验。

## 日志

生命周期、命中数量、耗时，不记录名称、向量、完整备份或过滤值。

## 验证

2026-10-10 真实运行通过；命中 1 条、过滤命中 1 条、无命中 [[]]；报告见验收文档。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

2026-10-10：主键精确过滤和无命中过滤改用公共 `build_milvus_string_eq_filter`，统一字符串转义。输入、返回值及只读行为不变。

