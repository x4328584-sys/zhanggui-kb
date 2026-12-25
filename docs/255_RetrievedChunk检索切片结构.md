# RetrievedChunk：检索命中结构

输入：未来 Milvus 适配节点将 SDK 的命中结果转换为本结构；输出：供各路结果和最终 retrieved_chunks 使用。

按查询流程图扩展后，必需字段为 evidence_id、source_type、file_title、content。source_type 为 milvus / web / knowledge_graph；pk 与 item_name 改为可选，网页与图谱不再被迫伪造数据库字段。Milvus 适配仍应返回真实 pk、collection_name 和原业务列。

可选字段包括 collection_name、source_chunk_id、parent_title、import_version、score、score_type、metadata，以及 source_url、graph_entity_ids、retrieval_directions、source_ranks、source_scores、rrf_score、rerank_score。不要求检索补齐导入切片的行号、字符范围和向量等字段。

evidence_id 必须稳定且带来源命名空间，例如 Milvus 的集合+主键、网页规范URL与片段内容的哈希、图谱中事实/关系的标识。实际生成与去重由后续适配/融合节点负责；不能只用网页标题或正文相似就直接跨源合并。相同证据在问题向量与HyDE方向出现时保留两路排名，RRF后归并为同一个候选。

score/score_type 是来源原始分数；source_ranks/source_scores 保存各方向名次与分数，rrf_score 和 rerank_score 分开记录，不覆盖原始分数。file_title 对网页是页面标题，对图谱是事实或关系标题。

pk 为 Milvus 自增整数主键；source_chunk_id 为源切片字符串标识，二者不能混用。跨集合去重时必须使用 collection_name + pk，不能假定 pk 跨集合唯一。存在多个版本时应经过项目版本过滤检索封装，类型定义本身不会替代版本过滤。

score 保留原分数，score_type 说明含义，例如 IP、COSINE、weighted；不同方向结果保存在不同的分支键下，不直接比较或把各路分数当作同一种分数。融合规则留给后续节点。

日志：只记录数量等统计，不打印 content、metadata 或签名链接。验证：tests/check_retrieval_state.py 覆盖 pk、集合名、分数和嵌套 metadata 在合并中的保留及深拷贝隔离；完整字段/分数运行时校验由后续检索适配节点负责。
