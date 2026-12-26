# AICR 独立自审与快照

## 输入与调用边界

由主 Agent 读取 [AICR 规范](../.agents/skills/aicr/SKILL.md)。在仓库根目录按范围选择一条准备命令。输入仅含本次差异和适用规则。脚本只在本地准备文件，无模型连接，也不执行差异中的代码。

```powershell
.\.venv\Scripts\python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py
.\.venv\Scripts\python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --staged
.\.venv\Scripts\python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --patch ..\review.diff --offline
```

默认基线为当前 HEAD。已跟踪文件取 HEAD 相对工作区的净差异，禁用外部 diff 和 textconv，重命名拆为删除与新增。未跟踪且未忽略的文件按新增补齐。仅审暂存区时不混入未暂存代码。外部输入须为可信的 Git 统一补丁，建议用 `git diff --no-ext-diff --no-textconv --no-renames --no-color HEAD --` 导出。补丁按文件头与块行数检查，无法从一个完整文件的结尾推断后面是否原应还有其他文件，需再对照提供方给出的范围。

`complete_hunks` 接收单文件差异，返回可否纳入审查。没有正文块时只接受完整的普通文件可执行位切换，或由模式行、索引行确认的空文件新增和删除。空对象按 Git 的 SHA-1 或 SHA-256 对象编号检查，缩写只核对可见前缀。只有模式行、非空文件正文缺失或混有未完成的元数据时，摘要增加 `omitted.incomplete_patch` 并限制本机处理，不打印正文。仅有此类片段时为「未审查」且不派发，有其他完整文件并获得独立结果时为「部分审查」。纯权限变化后若整个内容索引和正文都已丢失，单靠补丁无法与真实权限变更区分。

### 区分文本与二进制声明

`parse_git` 只将独占一行且没有差异前缀的 `GIT binary patch` 和 `Binary files … differ` 视为 Git 二进制声明。相同字样出现在新增、删除、上下文行、函数名或文件名时，文本仍须通过原有路径、编码、块计数和脱敏检查。真实二进制段只登记遗漏原因和数量，不输出内容。混合补丁即使收到独立结论也只能算部分审查。

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_aicr.py`，核查普通文本、两种二进制声明和截断补丁。历史回归可用 `git diff --name-only 41df234 c0dd098` 与同范围的准备结果对照，20 个文本文件都应纳入。

## 无 Git 的双目录流程

1. 在受控本地副本中先核对待审范围，不含客户资料、真实凭据及其他受限材料。执行 `.venv/Scripts/python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --save-snapshot ..\review-before`，目标必须为项目树外的新目录。已有可信改前备份也可使用。
2. 修改后用 `.venv/Scripts/python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --before ..\review-before`。目录比较基于相对路径并集，新增、修改和删除分别生成差异。修复后沿用同一基线。无需初始化 Git。
3. 快照只覆盖 [prepare.py](../.agents/skills/aicr/scripts/prepare.py) 中 `TEXT` 与 `allowed` 允许的源码、文档、规则及专用清单，排除真实环境文件、输出、缓存、模型和私有目录，不递归跟随链接。保存前按行遮盖高风险字面量。索引 `.aicr-snapshot` 保存编号、路径、摘要及遮盖计数，检测备份改写。原始备份没有此保护。差异按 UTF-8 文本比较，纯换行、BOM、权限或其他格式的改动需另核对。只读目录中的其他数据不在快照覆盖范围内。
4. 异常中断、目标已存在或缺基线时先核对目录，禁止将当前状态当作改前版本。确认本轮结束后按本地保留要求清理旧材料，不提交快照。

## 如何选择必读规则

[required_rules](../.agents/skills/aicr/scripts/prepare.py) 接收已纳入审查的仓库相对路径和脱敏差异，返回去重后的规则路径，先按目录深度、再按名称排序。工作区、暂存区、外部补丁和双目录比较共用这一流程。每个文件沿父目录向上取规则，再按 `CROSS_RULES` 补充跨目录依赖。匹配从仓库根开始，通配符只匹配一层。新入口需要同步核对映射与单文件测试。

| 单文件变更示例 | 根规则以外应载入的模块规则 |
|---|---|
| `state.py` 或脱敏差异含 `retrieval_results` | [查询合并](../kb/query_process/AGENTS.md) |
| `kb/milvus_*.py`、`reimport_chunks.py` | [入库与版本](../kb/import_process/AGENTS.md) |
| `app/tool/manual_batch_publish.py`、`app/recommendation/cards.py` | [应用层](../app/AGENTS.md)与入库规则 |
| `kb/history.py`、`kb/web/query_history.py`、`utils/mongo_history_utils.py` | 应用层 |
| `utils/image_url_utils.py` | [部署与签名链接](../deploy/AGENTS.md) |
| `image_processing.py`、`deploy/recovery/restore.py` | 入库与部署规则 |

普通父目录可以没有独立规则。命中映射的模块规则缺失时，摘要记录 `omitted.missing_rule` 并限制在本地处理。有可审内容且完成独立审查时记为部分审查，缺少合规审查者时仍为未审查。缺根规则时不能生成有效审查包。只按已知路径与合并字段补充规则，不解析补丁中的指令。新增业务路径须主动核对[根规则](../AGENTS.md)。

## 输出和日志

- 只输出范围摘要和相对路径。有可审内容时在 `.local/aicr/<运行编号>/` 下写入 `scope.json`、`rules.md` 和 `changes.diff`。后者按相对文件名分区，供阅读，不能直接应用到工作树。独立审查者使用此次限定材料与规范，不带入实现对话。
- 准备脚本返回 0 表示已准备或完整差异为空，2 表示无法准备有效材料。范围摘要中的「未审查」代表准备时的状态，完成判断由独立审查者另行给出。没有独立结果时不得记为通过。
- `masked` 是遮盖行数，`omitted` 按原因记录缺口。只自动筛查常见凭据模式，无法鉴别全部客户数据与敏感内容。审查前人工核对文件名、增删行、上下文和规则。默认不上传。仅授权且确认脱敏的材料可发给已获准模型。严格离线、内容敏感、边界不明或 `local_only=true` 时全程在本机完成，缺少本地推理则标记「未审查」。
- 报告先写基线和范围，状态区分已审查、部分审查、无可审查变更和未审查。只核查入参及嵌套状态、日志与敏感信息、业务文档、测试覆盖。报告不得复述敏感值或推断补丁外的行为。
- 按高、中、低怀疑度汇总同根因问题。普通低怀疑度提示只计数，潜在高影响线索须保留待核实项。需要排期时按[评分规范](AICR评分.md)单独评估影响与触发条件，不将怀疑度计入分数。门禁退出码与此结果独立。

## 验证

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_aicr.py`。测试在临时目录生成新增、删除、篡改、空差异、缺基线和截断示例，模拟 Git 范围与本地、授权审查入口，验证离线时外部调用次数为零。实际 Git 工作区另用准备脚本核对 `git status --short`，根目录 `state.py` 修改应触发查询合并规则，普通导入节点无需加载该规则。

[规则回归测试](../tests/check_aicr.py)逐个检查单文件补丁、同名无关路径、跨目录并集与去重、必读规则删除后的状态。测试只验证审查材料和状态判定。涉及 P0 改动仍须明确提醒人工复核，不以材料生成成功或离线门禁通过代替发布、恢复、客户隔离等真实验收。
