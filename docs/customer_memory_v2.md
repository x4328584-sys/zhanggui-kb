# 掌柜智库客户记忆 V2

[普通问答](http://127.0.0.1:8000/query.html)已默认采用 P32 并启用手册优先。使用组合入口的 `-P32Preview` 开关仍可打开[独立试用](P32独立试用与记忆隔离.md)。试用页运行原始 P32，使用独立客户空间，不迁移普通页或试用页的记忆。

## 当前阶段与下一阶段

P26 曾通过[跨型号独立验收](跨型号比较与独立验收V2.md)，保留为回退版本。本次[普通会话与发布验收](P34普通会话与发布验收.md)覆盖真实跨会话记忆、设备指代、双商品比较、更正、遗忘和历史引用。后续继续观察同品类多设备、需要官网资料的提问与长对话。

已接入[办公需求与预算](客户办公需求与预算.md)、[会话历史回顾](当前会话回顾.md)和[全库规格卡与个性化推荐](全库规格卡与个性化推荐.md)。运行组合服务时，普通问答页直接接受选购条件。选型目录覆盖当前 10 个品类，打印机仍保留印量、翻面及网络共用规则。推荐与后台提取并行，不要求先有具体型号。

- 优先处理“我第一次问了什么”“上一句说了什么”“第 N 次问了什么”。按当前客户和会话定位 MongoDB 中本次提问之前的用户消息，不计助手回复。超过最近 20 条消息时仍要能定位第一问。
- 支持回顾本次确认过的商品和列出最近 8 个不同话题。纯历史问题在新主题隔离和商品检索前分流，不引用商品手册。询问预算、在用设备等有效客户事实仍走长期记忆。
- 验收覆盖空会话、序号越界、跨会话隔离、历史已清空和记忆已更正或遗忘。保留失效信息过滤，禁止将作废原文重新送入模型。

## 当前运行边界

原 Web 启动入口默认关闭长期记忆。组合启动使用掌柜 8000、拾忆 8001、Hindsight 8888 和管理界面 9999。四个服务只绑定本机。拾忆仍使用自己的 SQLite 和 personal Bank，掌柜每个客户的 Bank 名由 zg- 和身份摘要组成，权威记录在掌柜 MongoDB。官方控制台属于本机管理员，可看到多个 Bank，不可用作客户界面。

重建环境从本机回环端口通过双向证书通道访问专用云主机。掌柜 .env 中的回环地址要保留。服务状态和重建方式见[云服务器重建与验收](云服务器重建与验收.md)。不要使用 RAGFlow 主机、VPC 网段、DNS 或此前已释放的地址。

## 启动和退出

项目根目录为 E 盘大模型代码下的掌柜智库。先进入该目录。执行策略只作用于当前 PowerShell 进程。

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
Set-Location 'E:\大模型代码\掌柜智库'
.\deploy\memory\start.ps1
```

启动时自动读取 .local/recovery/active.json，复用或启动加密通道，再检查 MongoDB 和 Milvus。如云主机重新分配地址，请在腾讯云控制台核实同一实例的主 IPv4 公网 IP，停止原组合服务和对应的本机通道进程，更新 active.json 的 ip 并重新启动。更换本机网络时核对安全组的单个来源 IP。检查脚本在回环模式下拒绝用 --host 改发到公网，在发起连接前退出，防止发送明文凭证。可用 tests/check_cvm_recovery.py 验证。

需要逐项检查四个服务时，在掌柜根目录运行以下命令。日志只返回状态和异常类型。

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\deploy\recovery\connect.ps1
.\.venv\Scripts\python.exe .\deploy\memory\check_server.py
```

若当前是独立拾忆，先运行拾忆 stop.cmd。组合模式下使用掌柜 deploy/memory/stop.ps1 关闭掌柜、拾忆、引擎与控制台，本机转发和云主机继续运行。关闭后可独立启动拾忆，恢复官方本地加载模型。组合脚本的 -InferenceOnly 仅用于不启动客户记忆时验证回调，-NoPanel 跳过控制台。服务日志与共享运行目录在 E:\大模型代码\memory_assistant_runtime\zhanggui。

完整模式打开 http://127.0.0.1:8000/query.html 进入客户记忆面板。新会话保留同一身份的客户信息，清空历史会删除本会话原文。忘记使单条客户记忆失效，保留原文供本人查阅。对照 [状态与投递](customer_memory_outbox.md)、[推理接口](customer_memory_tei.md)、[检索流程](customer_memory_turn.md) 和 [接口说明](customer_memory_api.md)。

## 切换配置与回滚

[组合启动脚本](../deploy/memory/start.ps1)只在启动掌柜子进程时给未设置或空的 `RAG_QUERY_PROFILE` 赋值 `p32-combined`。历史专项验收开关仍沿用 P26。子进程继承配置后，脚本在 finally 中恢复调用者原值，启动失败也会恢复。没有显式覆盖时，拾忆和后续离线测试不会继承 P32。自行设置的环境变量会保留，仍会影响从同一终端启动的其他程序。

普通页使用掌柜进程的配置。单次评测的 `use_query_profile(...)` 优先级更高。直接运行 Python 且未设置环境变量时，[查询配置](../app/query_process/tuning.py)继续回退到 `baseline`。日常不传 `-P26Preview`，此时 `/p26.html` 返回 404。对照 P32 与 P26 时可用 `-P26Preview`。对照 P26 与 P27 时，显式指定 `p26-subject` 后再打开 [P27 试用](P27本机试用与主图验收.md)。P26 与 P27 页隔离聊天会话，共享本人长期记忆。

已运行的服务需要重启才会切换配置。下列命令仅用于从运行中的组合模式回滚，重启期间四个本机服务会短暂中断。在独立的 PowerShell 进程中指定旧配置，避免影响当前终端。

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
Set-Location -LiteralPath 'E:\大模型代码\掌柜智库'
.\deploy\memory\stop.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command {
    $env:RAG_QUERY_PROFILE = 'p26-subject'
    & .\deploy\memory\start.ps1
}
```

恢复 P32 时，在未设置 `RAG_QUERY_PROFILE` 的终端正常重启组合服务。默认启动会显示 `Query profile: p32-combined (default)`。服务日志在共享运行目录的 `server.err`。用普通会话比较两款完整型号时可检查 `intent.subject` 的 `explicit_pair`、`needs_query_plan` 的双商品对比分支和 `node_query_plan` 的并行计划。历史依据及分项验证见[普通会话与发布验收](P34普通会话与发布验收.md)。

2026 年 12 月 15 日切换后，[普通页接口实测](../outputs/retrieval_eval/phase26_default/smoke.json)完成双型号并行检索，未触发记忆抽取。测试聊天已清理。[服务复核](../outputs/retrieval_eval/phase26_default/recovery.json)包含本机和云端状态，以及配置文件与独立报告摘要核对结果。

## 验证

- tests/check_memory_outbox.py 使用独立测试端口 27189，不指向业务库。
- tests/check_memory_tei.py 用十路模拟检查专有线程池、同步互斥、超时、鉴权和回压。
- tests/check_memory_engine_live.py 在随机测试 Bank 里写入虚构客户条件，并行 10 次真实 Recall，验证文档删除并清理测试 Bank。
- tests/check_customer_memory.py 覆盖 V1 升级、三路分流、跨客户访问、混合查询范围、历史重建和后台任务。只在测试环境引入 mongomock 4.3.0。
- tests/check_customer_memory_live.py 使用 Mongo 测试替身，真实调用 Qwen 和 Hindsight，验证三个会话内更正、遗忘与同句保留。两项 live 脚本会使用已有模型 API 额度。
- tests/check_memory_mixed_live.py 需完整组合服务、专用测试客户、已存入并同步的测试记忆“我家客厅45平米”以及库中存在的产品。通过进程变量 ZG_MEMORY_TEST_TOKEN 和 ZG_TEST_CATALOG_MODEL 传递测试客户令牌和商品型号。脚本会提交十段合成对话，保留测试历史，会使用模型额度。
- 可设 ZG_TEST_CATALOG_QUESTION 指定“说明书中”之后的问题，默认问适用面积。使用显示器时可问“安装底座支架前要注意什么？”。十个独立会话各自检查完成状态、客厅记忆、商品引文及检索节点，输出成功数、最慢耗时、失败环节或错误类型。同一会话重复提交会触发 409。

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
$env:PYTHONPATH="$PWD;E:\大模型代码\memory_assistant_runtime\zhanggui\test-deps"
.\.venv\Scripts\python.exe tests/check_customer_memory.py
.\.venv\Scripts\python.exe tests/check_memory_tei.py
node tests/check_multiquery_frontend.cjs
```

首次部署到另一台开发机时，安装测试依赖到隔离目录，运行时无需 mongomock。项目 .venv 和模型路径沿用掌柜配置。
