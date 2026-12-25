# ProjectBGEEmbeddings 稠密向量适配

单文本入口 `embed_query(text)` 返回一行浮点向量，批量入口 `embed_documents(texts)` 返回与输入逐项对应的向量列表。空列表立即返回空列表。

适配器使用 `load_item_config()` 读取本地 BGE-M3 参数，通过 `dataclasses.replace` 将评估专用 token 上限设为配置值与 2048 的较大值。生产节点使用的原配置保持不变。清理两端空白后每条最多取 1800 个字符，空字符串用 `[EMPTY]` 占位，保持每行对齐。项目原编码器仍会做 token 数和向量合法性检查。

调用 `kb.import_process.bge_embeddings.encode_bge_texts`，保留返回值中的 `dense`，供相关性和正确性的语义相似度计算。字符截短仅影响这两项的向量输入；提供给裁判模型的检索上下文保持原样。第一次真正编码时才加载模型。编码器沿用项目的本地路径、推理锁和批次日志。调整输入时仅以 WARNING 记录截短和空项的数量。

离线验证位于 `tests/test_ragas_judge.py` 的 `test_embedding_shape_and_limits`。它替换编码器，断言输入行数、字符长度、原配置不变和 dense 输出。
