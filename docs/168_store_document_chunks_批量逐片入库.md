# store_document_chunks：批量逐片入库

该函数为旧手动主键集合兼容工具，当前 node_import_milvus 已改用 milvus_auto_import.py 中的严格 AutoID 流程，不再调用本函数。不要用本函数操作新 AutoID v2 集合，Schema 不兼容会拒绝。当前流程见文档 176、180～186。

代码：`kb/import_process/chunk_storage.py`。输入含 chunks、主体关联及 chunk_embedding_status/failed_ids 的状态、配置和可选测试客户端；输出入库相关局部状态，不修改原切片。

只接受本次已完成或部分完成的切片向量。向量失败 ID 即使带旧向量也跳过；未执行向量步骤时不上传旧数据。缺服务地址标记 pending_config。每片独立验证，校验失败计入失败列表，其他合格片继续。

通过全局 MilvusClientManager 复用连接。集合检查成功后，按 MILVUS_CHUNK_BATCH_SIZE 分批 upsert，每个切片仍是一条数据库记录。仅当服务回执数量和主键列表均与本批一致时，计为确认写入。单批异常或回执不完整，记为未确认失败并继续下一批；可用稳定主键重试，不重复增加同一主键记录。

返回状态 stored/partial/failed/skipped/pending_config，集合名、total/stored/failed/skipped/batches/failed_batches 统计、失败/跳过切片编号和已确认数据库主键。网络超时可能出现服务已写入但回执丢失，故 failed 表示本次未确认，不保证服务端无该记录。

日志覆盖开始、单片校验失败、连接/集合失败、批次开始/完成、确认数量及汇总，远程等待每 15 秒提示。异常只记录类型/位置。没有跨批事务；不会自动删除文档改版后已不再出现的旧切片，当前幂等保证针对相同文档与 chunk_id。

验证：离线模拟中间批次失败、错误回执、跳过旧向量、字段错误后继续、缺配置不联网；真实执行两次 upsert 并强一致回读，确认仍为 35 个主键，再执行混合搜索。

参考：[Milvus upsert](https://milvus.io/docs/v2.6.x/upsert-entities.md)。
