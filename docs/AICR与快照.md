# AICR 独立自审与快照

## 输入与调用边界

由主 Agent 读取 [AICR 规范](../.agents/skills/aicr/SKILL.md)。在仓库根目录按范围选择一条准备命令。输入仅含本次差异和适用规则。脚本只在本地准备文件，无模型连接，也不执行差异中的代码。

```powershell
.\.venv\Scripts\python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py
.\.venv\Scripts\python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --staged
.\.venv\Scripts\python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --patch ..\review.diff --offline
```

默认基线为当前 HEAD。已跟踪文件取 HEAD 相对工作区的净差异，禁用外部 diff 和 textconv，重命名拆为删除与新增。未跟踪且未忽略的文件按新增补齐。仅审暂存区时不混入未暂存代码。外部输入须为可信的 Git 统一补丁，建议用 `git diff --no-ext-diff --no-textconv --no-renames --no-color HEAD --` 导出。补丁按文件头与块行数检查，无法从一个完整文件的结尾推断后面是否原应还有其他文件，需再对照提供方给出的范围。

## 无 Git 的双目录流程

1. 在受控本地副本中先核对待审范围，不含客户资料、真实凭据及其他受限材料。执行 `.venv/Scripts/python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --save-snapshot ..\review-before`，目标必须为项目树外的新目录。已有可信改前备份也可使用。
2. 修改后用 `.venv/Scripts/python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py --before ..\review-before`。目录比较基于相对路径并集，新增、修改和删除分别生成差异。修复后沿用同一基线。无需初始化 Git。
3. 快照只覆盖 [prepare.py](../.agents/skills/aicr/scripts/prepare.py) 中 `TEXT` 与 `allowed` 允许的源码、文档、规则及专用清单，排除真实环境文件、输出、缓存、模型和私有目录，不递归跟随链接。保存前按行遮盖高风险字面量。索引 `.aicr-snapshot` 保存编号、路径、摘要及遮盖计数，检测备份改写。原始备份没有此保护。差异按 UTF-8 文本比较，纯换行、BOM、权限或其他格式的改动需另核对。只读目录中的其他数据不在快照覆盖范围内。
4. 异常中断、目标已存在或缺基线时先核对目录，禁止将当前状态当作改前版本。确认本轮结束后按本地保留要求清理旧材料，不提交快照。

## 输出和日志

- 只输出范围摘要和相对路径。有可审内容时在 `.local/aicr/<运行编号>/` 下写入 `scope.json`、`rules.md` 和 `changes.diff`。后者按相对文件名分区，供阅读，不能直接应用到工作树。只读取实际路径关联规则及合并器跨目录依赖。独立审查者使用此次限定材料与规范，不带入实现对话。
- 准备脚本返回 0 表示已准备或完整差异为空，2 表示无法准备有效材料。范围摘要中的「未审查」代表准备时的状态，完成判断由独立审查者另行给出。没有独立结果时不得记为通过。
- `masked` 是遮盖行数，`omitted` 按原因记录缺口。只自动筛查常见凭据模式，无法鉴别全部客户数据与敏感内容。审查前人工核对文件名、增删行、上下文和规则。默认不上传。仅授权且确认脱敏的材料可发给已获准模型。严格离线、内容敏感、边界不明或 `local_only=true` 时全程在本机完成，缺少本地推理则标记「未审查」。
- 报告先写基线和范围，状态区分已审查、部分审查、无可审查变更和未审查。按高、中、低怀疑度汇总同根因问题，低怀疑度只报数量。只核查入参及嵌套状态、日志与敏感信息、业务文档、测试覆盖。避免推断补丁之外的代码。报告不得复述敏感值，门禁退出码与此结果独立。

## 验证

运行 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --only check_aicr.py`。测试在临时目录生成新增、删除、篡改、空差异、缺基线和截断示例，模拟 Git 范围与本地、授权审查入口，验证离线时外部调用次数为零。实际 Git 工作区另用准备脚本核对 `git status --short`，根目录 `state.py` 修改应触发查询合并规则，普通导入节点无需加载该规则。
