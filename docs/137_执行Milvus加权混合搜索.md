> 2026-10-10 版本发布更新：当前切片集合自动附加生效版本过滤，Dense/Sparse两路保留原expr和expr_params并AND新条件，强制Strong。version_settings用于显式配置；默认读取环境。注册表失败返回None且不会无过滤重试。主体集合逻辑保持原有行为。详见196，真实9次混合查询通过。

# 执行Milvus加权混合搜索

对应：`hybrid_search`。业务文件：`kb/milvus_client.py`；测试入口按标题所列文件。

## 输入

原生 SDK client、collection_name、reqs；默认权重 (0.5,0.5)、norm_score=True、limit=5、output_fields=None、search_params=None；可选 timeout 默认 30 秒。

## 输出

成功返回 SDK 原始 List[List[dict]]；单查询无命中为 [[]]；网络/SDK 搜索失败返回 None。本地参数错误抛 ValueError，不伪装为空结果。

## 流程

先验证参数、集合名及 1～300 秒超时，再使用 WeightedRanker(*weights, norm_score=...) 调用 SDK hybrid_search。每路候选数量由请求决定，最终条数由 limit 决定。SDK 没有与普通 search 完全相同的顶层 search_params 参数，因此先拆解 ef/topk 等再正确传入。评分归一化指融合前的分数处理，不是重新进行向量 L2 归一化。

## 日志

开始、权重、是否评分归一化、最终数量、命中数、耗时；失败记录 ERROR 后返回 None。外层“完成”表示函数已返回，需以 None 和 ERROR 判断业务失败。长等待每 15 秒提示。

## 验证

离线测试服务异常与无命中区分、错误信息脱敏；真实服务器验证 norm_score True/False、加权命中及无命中。

离线检查：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

