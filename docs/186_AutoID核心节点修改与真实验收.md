# AutoID 核心节点修改与真实验收

日期：2026-10-10 21:59。核心节点已按最新要求改为全量校验 → 环境准备 → 按 item_name 清理 → 批插入 → AutoID 回填。任何阶段失败抛 ValueError，终止下游。

## 实际结果

| 项目 | 结果 |
| --- | --- |
| 当前集合 | zhanggui_chunks_bge_m3_auto_v2 |
| 主键 | chunk_id，INT64 AutoID |
| 正式切片 | 35 / 35 入库与回填成功 |
| 向量维度 | 1024 |
| 原编号 | 每片 source_chunk_id 保留 |
| 重复正式导入 | 删除同名旧 35 条，重新插入后仍为 35 条 |
| 同名跨文档测试 | 旧 3+1 条全部清理，再写入新 2 条 |
| 其他商品 | 保留不受影响 |
| 正文、元数据、双向量 | 逐条回读通过 |
| 混合检索 | 3 个自身向量探针通过 |
| 旧手动主键集合 | 保持不变，未删除 |
| 原本地备份 | 未修改 |
| 模型调用 | 0 |
| 隔离测试集合 | 已移除 |

机器报告：outputs/auto_import_check_0xz86fwi/report.json。

最终带自增 ID 的切片：outputs/auto_import_check_0xz86fwi/milvus_import_51_u2dwj/chunks.json。

日志：outputs/auto_import_check_0xz86fwi/logs/workflow_20261010_215919_3f7ad33a.log。

离线共 46 组通过：严格入库 5、主体 11、入口 5、BGE 8、LangGraph 状态 7、Milvus 客户端 10。验证了非法末片在删除前拒绝、中途批次失败不继续、ValueError 统一异常和下游终止。真实测试修正并覆盖了 SDK INT64 回执采用 protobuf 序列容器的适配；检索结果按真实主键 chunk_id 读取。

## 当前行为与旧版本区别

.env、.env.example 与默认配置都切换为 AutoID v2 集合，旧 v1 作为历史数据保留，不与当前集合混用。节点不再使用旧版 store_document_chunks 的手动主键 upsert 或文档差集清理。

同 item_name 的所有旧记录会被替换，包括不同文档。先删后插不具备自动回滚；删除后失败可能没有旧记录，插入中途失败可能留有部分新记录。节点会抛错，但这不是数据库事务保证。重试需完整同名商品输入，生成的新 chunk_id 不保证连续或与上次相同。
