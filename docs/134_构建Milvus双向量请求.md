# 构建Milvus双向量请求

对应：`build_hybrid_search_requests`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

一条 Dense 向量、一条 Sparse 字典；可选 dense_params、sparse_params、expr、limit（默认 5）。

## 输出

固定顺序 [dense_req, sparse_req]，字段分别为 dense、sparse，每路只含一条查询。通用默认指标 COSINE/IP。

## 流程

校验 Dense 一维、非空、有限、非零和 float32 数值范围；Sparse 接受 Python/NumPy 整数键及 JSON 十进制字符串键，统一为 int/float，拒绝重复键、越界、负数和非有限数，省略零权重。参数深复制，两个请求共享过滤表达式的值，不修改调用方对象。不会额外归一化向量。显式 metric_type 必须匹配目标集合索引，不能把已有 IP 集合直接当成 COSINE 集合。

## 日志

记录开始、完成、耗时、Dense 维数、Sparse 非零项数、是否筛选及候选数量，不记录向量或 expr 内容。

## 验证

离线检查请求顺序、过滤一致、NumPy/JSON 类型转换、参数修改隔离，以及空向量、重复键、NaN、无穷大、错误形状等边界。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

