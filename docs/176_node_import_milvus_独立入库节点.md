# node_import_milvus：切片版本发布

输入：共享 WorkflowState，非空 chunks、task_id、item_name、完整 Dense/Sparse。返回局部更新，LangGraph 自动合并，不修改原始状态。

执行顺序：
1. 全量预检文本、关联、1024 维 Dense 与 Sparse。
2. 连接全局客户端，准备 AutoID 集合与 IP/IP 索引。
3. 初始化版本表，首次登记无版本历史数据；尝试清理以前已过期的退役/失败版本；创建 staging 候选。
4. 给每片 metadata 写入 import_version，串行分批插入，回填自增 chunk_id；只按当前候选版本强一致核对 ID/源编号/任务编号。
5. 保存候选 JSON；SQLite 事务比较 base 并切换 active，最后返回 complete。

同 item_name 的本次输入仍代表完整替换集，跨文档同商品应一起提供。变化是先完整写新版本、确认后切换检索，不在写入前删除旧数据。每次重导入会产生新 AutoID；source_chunk_id 保存业务源编号。

新字段：chunks[].import_version、milvus_import_version、milvus_version_db_path。chunk_cleanup_status=deferred，chunk_cleanup_stats.versions_deleted 是此次收走的早前过期版本数，不是切片数。当前新退役版本默认保留至少 3600 秒，在后续入库时尝试清理；没有后台定时任务。

发布前失败抛 ValueError，旧指针不变，失败候选不可见。并发同商品用 SQLite CAS 处理，后一候选必须重试。进程在发布提交后退出时新版本可能已经生效，调用方应检查版本表，不能仅凭未收到返回值认定未发布。Milvus 与 SQLite 不是跨库事务。

共享本地 SQLite 是本方案必需数据，所有应用进程必须使用同一路径；备份不能只保留 JSON 或 Milvus。多台应用服务器应改为共享事务数据库。原生 SDK/Attu 不自动过滤版本，项目搜索必须走 kb.milvus_client 的 hybrid_search。

日志：阶段、批次、结果数、路径、耗时、等待和脱敏异常。清理失败 WARNING，可继续发布；关键阶段失败 ERROR。验证：tests/check_import_milvus.py、tests/check_import_milvus_live.py。实测报告见 docs/199_版本发布故障恢复验收.md。
