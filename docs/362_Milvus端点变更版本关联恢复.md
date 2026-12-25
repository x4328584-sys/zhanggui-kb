# Milvus 端点变化后的版本作用域恢复

## 背景与范围

`VersionRegistry` 使用服务地址、数据库名、集合名计算本地 `scope`。服务器公网地址变化后，原有 Milvus 数据仍在，但当前地址不能命中旧的本地登记。不能绕过版本过滤，否则会同时检索到已退役和生效的数据。

只读核对发现：当前 `zhanggui_chunks_bge_m3_auto_v3` 共 68 条，两个版本各 34 条。唯一旧作用域具有匹配的一个 `active` 版本和一个 `retired` 版本，各自存在导入备份。当前地址对应的作用域没有业务登记。

一次性工具为 `.local/recover_milvus_scope.py`。脚本限定当前集合、68 条物理记录及两组 34 条版本，不是通用自动迁移器。它不调用 `VersionRegistry.bootstrap`，不创建或清理 Milvus 数据，也不修改远程索引。

## 输入与输出

- 从现有根目录 `.env` 读取 Milvus 连接及版本库位置；不打印凭据或服务地址。
- 版本库必须为项目 `.local/milvus_versions.sqlite3`，已存在且为 DELETE 日志模式。
- 无参数为只读核对，输出 `DRY_RUN_PASS`；重复应用后的核对输出 `ALREADY_APPLIED`。
- `--apply` 在完整核对后迁移本地作用域，输出 `APPLIED` 和本地 SQLite 备份路径。
- 失败输出异常类型及代码位置，退出码 1；不输出正文、商品名、完整状态或数据库异常正文。

## 各函数与核对流程

`open_registry` 只以 `mode=ro` 或 `mode=rw` 打开既有 SQLite 文件，校验 DELETE 模式和完整性。`snapshot` 读取 scopes、versions、active 的完整快照，用于核对期间的并发检测；快照不输出到日志。

`remote_rows` 通过现有 Milvus API 客户端、强一致分页读取全部 PK、商品、源切片编号、版本号。读取前后数量必须均为 68；拒绝重复 PK、无版本记录、非法版本号、数量漂移及不是两个 34 条版本的情况，不读取正文和向量。

`check_backups` 读取项目 `outputs` 内的原导入 JSON，逐版本核对集合、商品、版本号、完整 PK 与源编号映射、存储数量、失败和跳过列表。生效及退役两份备份均须与远程对应记录完全一致；保存文件 SHA256 用于第二次核对，文件内容不输出。

`verify_plan` 要求远程所有版本仅匹配一个本地旧作用域；这个作用域仅包含一个 active 和一个 retired，无 staging/failed/legacy 或未知版本；active 指针必须准确关联生效版本。目标作用域必须没有 versions/active 记录，允许仅存在空 scopes 行。重复执行时仅在当前作用域完整通过相同核对后认定已完成。

`make_backup` 使用 SQLite backup API 在项目 `.local` 下生成带 UTC 时间戳及随机后缀的独立备份，禁止覆盖既有文件，并确认备份与首次核对的三张表完整快照一致。

`apply_plan` 取得本地 `BEGIN EXCLUSIVE` 锁后，重新执行全部本地、远程、备份核对；快照、远程映射或备份文件哈希只要变化就回滚。随后只变更 versions、active 和 scopes 的 scope 字段，保留版本号、状态、商品、时间、原备份路径和发布指针。提交前将三张表与预期迁移结果逐项对照；其他作用域必须完全不变。

## 执行与验证方式

脚本准备阶段只进行语法检查，不执行恢复。由主代理复核脚本和计划后，先运行默认只读模式；核对成功后才运行 `--apply`。执行时避免发起新的导入任务；排他事务会阻止使用同一版本库的应用发布及清理。

当前验收记录：主代理已完成脚本审查并运行默认只读模式，返回 `DRY_RUN_PASS`；68 条远程记录、两份导入备份的完整映射核对一致，生效 34 条、退役 34 条，目标作用域为空。随后主代理执行 `--apply` 成功，仅迁移本地 2 个版本及 1 个生效指针关联，远程写入次数为 0。

SQLite 安全备份：`.local/milvus_versions_before_scope_recovery_20261104T151440968766Z_881f9ee7.sqlite3`。执行完成不等同于检索节点验收通过；真实检索测试结果由后续节点验收说明单独记录。

```powershell
.\.venv\Scripts\python.exe -X utf8 .local/recover_milvus_scope.py
.\.venv\Scripts\python.exe -X utf8 .local/recover_milvus_scope.py --apply
```

应用后应重新运行默认核对，返回 `ALREADY_APPLIED`；随后使用项目版本过滤搜索验证只允许生效版本的 34 条记录，远程物理总数仍为 68。脚本不删除退役版本。

任一前置条件失败时不修改原版本库；已生成的本地安全备份可保留。没有匹配备份时不以“最新版本”猜测生效指针，应先恢复可信登记。

## 2026-11-10 再次变更地址的恢复记录

用户确认公网地址改为 `119.45.191.251`。更新连接配置后，先执行只读核对，返回 `DRY_RUN_PASS`：远程仍为 68 条物理记录，其中生效 34 条、退役 34 条；两份导入备份的完整映射一致，新地址对应作用域为空。

随后执行本地作用域迁移，返回 `APPLIED`；仅调整本地版本登记和生效指针所属作用域，远程写入次数为 0。此次备份为 `.local/milvus_versions_before_scope_recovery_20261110T122704705338Z_f091a9a5.sqlite3`。

应用后再次执行默认只读核对，返回 `ALREADY_APPLIED`，仍确认 68 条物理记录、生效 34 条、退役 34 条及远程写入 0 次，重复核对未再次变更登记。

恢复后 `tests/check_rrf_live.py` 使用生效版本过滤完成真实两路召回与 RRF 验证：普通向量和 HyDE 各 5 条、重合 4 条、融合后 6 条。结果见 `outputs/rrf_live/result.json`，完整验证范围见 `docs/398_RRF节点验证记录.md`。没有绕过版本过滤，也没有重新导入或删除远程数据。
