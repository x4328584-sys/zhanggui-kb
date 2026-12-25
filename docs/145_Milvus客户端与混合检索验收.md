# Milvus 客户端与混合检索验收

日期：2026-10-10。服务：`129.211.164.73:19530`，Milvus 2.6.17。使用项目 `.venv`，未安装新依赖。

## 已完成

- `kb/milvus_client.py`：全局 `milvus_client`、线程安全的延迟连接、进程内 SDK 实例复用、显式关闭与重建。
- 两路 `AnnSearchRequest`：Dense/Sparse 向量与过滤条件，通用默认 COSINE/IP；项目 BGE-M3 自动适配现有 IP/IP 索引。
- `WeightedRanker`：默认权重 `(0.5, 0.5)`、`norm_score=True`、最终 limit=5，默认返回 item_name。
- 服务搜索失败返回 None；正常无命中返回 `[[]]`；本地参数错误显式抛出。
- ef 进入 Dense 请求，topk 转为最终 limit；请求对象深复制，输入不会原地修改。
- 项目与 SDK 错误日志脱敏，长等待周期性提示；docs/130～144 分别说明各函数及逻辑。

## 离线检查

命令：`.venv/Scripts/python.exe tests/check_milvus_client.py`。

10 组通过：请求结构、数值边界、过滤、NumPy/JSON 类型、参数复制、融合参数、无命中/失败区分、日志脱敏、8 线程仅初始化一次、连接失败不缓存、配置切换约束、关闭重建与查询关闭互斥。

回归命令：`.venv/Scripts/python.exe tests/check_items.py`；11 组主体节点检查通过。

## 真实只读检查

命令：

```powershell
.venv/Scripts/python.exe tests/check_milvus_hybrid_live.py --backup outputs/items_x04waj1y/chunks.json
```

真实集合：`zhanggui_items_bge_m3_v1`。读取此前入库的文档向量进行自身召回验证；未调用大模型、未新增或删除数据库记录。

| 检查 | 结果 |
|---|---|
| 两次获取原生客户端对象 | 同一个实例 |
| Dense/Sparse 指标 | IP / IP |
| 权重 (0.6, 0.4)，norm_score=True | 命中已有文档 1 条 |
| 按文档主键精确过滤，norm_score=False | 命中指定文档 1 条 |
| 不存在的文档主键过滤，topk=2 | `[[]]` |
| 默认 item_name 返回字段 | 与已入库备份一致 |
| 输入备份 | 未改变 |

报告：`outputs/deployment/milvus_hybrid_7b78b5adf0e642569827597671ef8bad.json`。

日志：`outputs/deployment/logs/workflow_20261010_195040_5dfa394d.log`。

限制：当前集合只含此测试文档的主体记录，本次证明接口、过滤、融合调用和返回格式正确，不代表多文档检索质量、权重最优性或并发吞吐已评测。长等待提示未在真实测试中触发；服务失败返回 None 与 SDK 日志脱敏通过离线故障注入验证。

## 参考依据

- [MilvusClient.hybrid_search 官方说明](https://milvus.io/api-reference/pymilvus/v2.5.x/MilvusClient/Vector/hybrid_search.md)
- [Weighted Ranker 官方说明](https://milvus.io/docs/weighted-ranker.md)
- 本地已安装 PyMilvus 2.6.17 的 `client/abstract.py` 和 `milvus_client/milvus_client.py`，已核对 AnnSearchRequest、WeightedRanker 的 norm_score 与 hybrid_search 参数签名。
