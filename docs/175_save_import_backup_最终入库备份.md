# save_import_backup：发布前候选备份

代码：kb/import_process/node_import_milvus.py。输入共享状态、已回填 ID 的局部更新和输出目录；返回新 JSON 路径。

独立目录 milvus_import_* 保存 schema_version=5、import_version、自增 chunk_id、source_chunk_id 和上份备份路径。写 .part、flush/fsync、原子替换；失败清理临时文件，不修改输入。

备份发生在发布之前，文件的 milvus_import_status 固定为 prepared，不能把文件存在当成已经发布。真正生效状态以 .local/milvus_versions.sqlite3 的 active 指针为准；节点发布成功后返回 complete。这样备份失败不会影响旧版本，发布提交后也不再因二次文件写入失败误报整批失败。

INFO 记录开始、路径、耗时，ERROR 仅类型和位置。验证备份故障旧版仍可查、原状态不变、版本和自增 ID 持久化。见 tests/check_milvus_versions.py。
