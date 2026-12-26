# GitHub Actions 离线门禁

在 [Actions 运行列表](https://github.com/x4328584-sys/zhanggui-kb/actions/workflows/offline-checks.yml) 选择提交，打开 `Offline checks` 查看每一步及通过数。需要重跑时可在原运行页重试，或选择 `Run workflow` 手动检查指定分支。

## 触发与输入

每次推送到任意分支，检查该次推送的最新提交，敏感信息另查推送范围内的中间版本。本机未推送的提交不会触发云端检查。拉取请求打开、重开或更新时另验合并结果。同仓分支可能同时出现推送和拉取请求两次运行。没有按路径跳过检查，也不因后续推送取消上一次运行。每周一 UTC 02:17 定时检查默认分支，另可手动触发。

[工作流](../.github/workflows/offline-checks.yml) 使用 GitHub 托管的 Windows 2025 和 Python 3.12，任务上限 30 分钟。仅申请仓库内容读取权限，检出后不保留 Git 凭据。三个官方 Action 均固定到完整提交号。无需提供模型或数据库密钥，不配置部署任务，也不变更分支保护或人工审批规则。

## 执行与结果

1. 检出完整历史供差异比较。先在任务摘要提示受保护文件的变更，再检查跟踪文件及传入提交的敏感信息。范围、退出码和本地钩子见[提交前与增量检查](提交前与增量检查.md)。
2. [CI 检查脚本](../tests/ci_checks.py) 的 `syntax` 模式对 Git 跟踪的所有 `.py` 文件做内存编译，不导入待检查的模块。警告保留提示，语法错误或空文件清单使任务失败。
3. 创建新的 `.venv`。按 [CI 依赖](../requirements-ci.txt) 和 [Windows 版本约束](../requirements-ci.lock.txt) 安装二进制包，再运行 `pip check`。依赖下载需要网络，缓存仅用于 pip。按 CPU 环境核对实际安装，检查 Markdown 相对链接，对改动行执行 Ruff。
4. 不传筛选参数，执行[离线门禁](离线门禁.md)。每个脚本的隔离与超时沿用本地设置。现有保护覆盖 Python 层，不提供操作系统级断网保证。
5. `report` 模式从干净工作区的 `outputs/offline_checks/*/report.json` 读取唯一一份报告，按[清单](../tests/offline_checks.json)逐项核对脚本顺序、退出码、保护标记及拦截原因，重新计算计数。漏跑、局部执行、脚本失败、报告缺失或多份报告均会使任务失败。清单会随项目变化，无需在工作流中维护脚本数量。

有效的全量结果会写入任务摘要，列出批准、执行、通过和失败数。仅把通过校验的固定字段写到运行机临时目录中的新 `report.json`，作为 `offline-report` 保留 7 天。完整执行且有脚本失败时保留[脱敏诊断](离线门禁故障定位.md)，附加输出和异常正文不会复制。语法或安装失败、门禁未完整运行、路径或字段校验失败时没有可上传的报告，先看对应步骤的日志。

## 本地复现与验证

请在干净的 Windows x64 开发副本中使用 Python 3.12，保留现有 GPU 项目的虚拟环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-ci.txt -c requirements-ci.lock.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -X utf8 tests/run_offline_checks.py
```

依赖变更时，在同一平台用 `uv pip compile --only-binary :all: --python .venv/Scripts/python.exe --no-header --no-annotate requirements-ci.txt -o requirements-ci.lock.txt` 刷新约束，复查差异，再从干净环境执行以上命令。

修改工作流后运行 `actionlint .github/workflows/offline-checks.yml` 和 `.venv/Scripts/python.exe -X utf8 tests/run_offline_checks.py --group tooling`。已用[合成项目](../tests/check_offline_runner.py)验证警告和错误不回显源码、成功报告、失败诊断、漏跑、顺序错误、保护标记、报告缺失及重复。推送后还要核对云端结论和归档文件。门禁不执行模型自审或真实服务联调，独立复审仍按 [AICR](AICR与快照.md) 进行。

## P0 人工复核与回退

主分支已要求 PR、与主分支同步及 GitHub Actions 提供的 `Offline checks`。管理员也受限，强制审批数为零。红色复核提示不自动阻止合并。请核对权限、依赖、例外范围和上传路径。回退本次静态检查时，在新分支撤销本次提交，按[回退说明](提交前与增量检查.md)处理本地钩子，保留原有必需任务，再跑全量并走 PR。若删除或重命名整个工作流任务，先协调分支保护，避免一直等待缺失的检查。
