# 独立 Milvus 入库节点验收

> 历史版本记录：当前核心节点已按最新要求改为同 item_name 先删后插、AutoID 回填、失败抛 ValueError。当前实现与验收见文档 176、180～186；原文描述不再代表当前流程。

日期：2026-10-10 21:39。`node_import_milvus` 已注册为 LangGraph 终点，使用共享 WorkflowState 并返回局部更新。

## 实际服务验证

| 项目 | 结果 |
| --- | --- |
| 文档更新清理 | 原 3 片更新为 2 片，其中保留 1 片、新增 1 片、删除过期 2 片 |
| 同名商品另一文件 | 原 1 片保留，未误删 |
| 重复导入 | 待清理 0 片，记录数量不增加 |
| 正式文件 | 35 / 35 写入确认，失败 0，跳过 0 |
| 正式文件旧片 | 前后均 35，无过期记录需要删除 |
| 节点最终状态 | complete |
| 原始备份 | 未修改 |
| 模型调用 | 0 |
| 隔离测试集合 | 验收后已移除 |

机器报告：`outputs/import_node_check_nl89t4wq/report.json`。

正式文件最终备份：`outputs/import_node_check_nl89t4wq/milvus_import_gwc2cqjt/chunks.json`。

日志：`outputs/import_node_check_nl89t4wq/logs/workflow_20261010_213930_df7f6977.log`。

## 离线检查

本次 44 组通过：check_import_milvus 6 组、check_items 11 组、check_item_entry 5 组、check_bge_adapter 8 组、check_state 7 组、check_chunk_storage 7 组。

检查范围包括：先写成功再清理、失败保留旧片、删除失败不伪报完成、同名异文件保护、快照后任务变更保护、分页迭代器关闭、缺配置零网络访问、备份失败传播、真实 LangGraph 节点顺序与状态合并。

## 使用范围

节点输入必须是当前文档的完整切片集。重试应提交完整状态，不能只传失败片子集进行文档替换。旧片清理按文件 ID 而非商品名进行。

没有跨批原子事务；已成功写入不会因后续失败回滚。同进程按文档串行，跨进程同文件并发导入仍需调用方协调。此节点负责持久化和维护现有双路索引；向量生成仍由前置主体节点调用已有向量化函数，问答节点未在此实现。
