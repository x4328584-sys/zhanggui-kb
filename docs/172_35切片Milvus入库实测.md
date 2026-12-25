# 35 切片 Milvus 真实入库结果

2026-10-10 21:22 验收通过，使用已有增强切片向量，没有重新解析文件或调用模型。

| 项目 | 结果 |
| --- | --- |
| 服务器 | 129.211.164.73:19530 |
| 数据库 | default |
| 切片集合 | zhanggui_chunks_bge_m3_v1 |
| 总切片 / 确认写入 | 35 / 35 |
| 失败 / 跳过 | 0 / 0 |
| 写入批次 | 2 批，32 + 3，每片一条记录 |
| 首次写入后记录数 | 35 |
| 再次写入后记录数 | 35 |
| 全部正文及元数据 | 逐条回读一致 |
| 全部 Dense / Sparse | 逐条回读校验通过 |
| 混合搜索 | 首、中、末 3 条自身向量检索均在 top 5 找到对应片 |
| 单例连接 | 已复用 |
| 原备份 | 未修改 |
| 模型调用 | 0 |

入库备份：`outputs/chunk_storage_5ahm7l5o/stored_chunks.json`。

机器报告：`outputs/chunk_storage_5ahm7l5o/report.json`。

日志：`outputs/chunk_storage_5ahm7l5o/logs/workflow_20261010_212249_e4cc7b4c.log`。

离线测试共 41 组通过：check_chunk_storage 7 组、check_item_entry 5 组、check_bge_adapter 8 组、check_items 11 组、check_milvus_client 10 组。覆盖失败批次继续、回执不完整、旧向量跳过、集合不兼容拒绝、配置、节点编排及单例连接。

在 [Attu](http://129.211.164.73:3000/#/connect) 连接现有服务器后，打开 default 下的 zhanggui_chunks_bge_m3_v1 查看记录。商品名、正文、切片编号等为可读字段，dense/sparse 为检索向量。

当前实现按文档 ID 与 chunk_id 幂等更新，没有自动删除文档改版后消失的旧片，也没有跨批事务；未确认的批次可按原主键重试。后续正常运行主体节点会自动执行逐片入库并保存各自状态，主体和切片写入结果分别统计。
