# 掌柜智库：任务分发与 PDF 结构化解析

[![主分支离线门禁](https://github.com/x4328584-sys/zhanggui-kb/actions/workflows/offline-checks.yml/badge.svg?branch=main)](https://github.com/x4328584-sys/zhanggui-kb/actions/workflows/offline-checks.yml)

推送或提交拉取请求时，[GitHub Actions 门禁](docs/GitHubActions.md)检查敏感信息、Python 语法、新增行缺陷、文档链接、依赖和全部已批准的离线入口，并提示受保护文件变更。公开仓库请先[配置本地提交前检查](docs/提交前与增量检查.md)。点击上方徽章查看运行结果和脱敏报告。

## 本地检查与独立自审

在项目根目录运行。默认执行所有已批准的离线脚本。日常可选核心组或单个脚本。

```powershell
.\.venv\Scripts\python.exe -X utf8 tests/run_offline_checks.py
.\.venv\Scripts\python.exe -X utf8 tests/run_offline_checks.py --group core
.\.venv\Scripts\python.exe -X utf8 tests/run_offline_checks.py --only check_state.py
```

报告在 `outputs/offline_checks/<运行编号>/report.json`。退出码 `0` 表示本次选中项全部通过，`1` 表示脚本失败，`2` 表示清单、选择或运行器错误。已有项目环境缺少内存 MongoDB 替身时，先按 [离线门禁](docs/离线门禁.md) 补装测试依赖。另见 [分类与验收](docs/离线检查分类与验收.md) 和 [故障定位](docs/离线门禁故障定位.md)。

在交付前调用 [AICR](.agents/skills/aicr/SKILL.md) 做独立自审。`.venv/Scripts/python.exe -X utf8 .agents/skills/aicr/scripts/prepare.py` 只准备本地材料，后续由独立 Agent 按 [自审与快照说明](docs/AICR与快照.md) 执行审查。门禁与审查分别报告。

## 业务入口

[客户记忆 V2 启动、服务检查和验证](docs/customer_memory_v2.md) · [共享推理接口](docs/customer_memory_tei.md) · [客户记忆工作流](docs/customer_memory_turn.md)

[正式验收方法](docs/P33正式验收方法.md) · [按需检索与主体确认](docs/P33按需检索和主体确认.md) · [独立盲测集](docs/P33独立盲测集.md) · [复现与预登记](docs/P33性能对照方法.md)

本机运行后可查看 `outputs/retrieval_eval/p33_acceptance/P33正式验收报告.md` 和 `outputs/retrieval_eval/p33_perf/P33性能与盲测准备.md`。这些报告仅保留在本机。

组合模式由 [deploy/memory/start.ps1](deploy/memory/start.ps1) 启动。[掌柜普通问答](http://127.0.0.1:8000/query.html) 默认使用 `p32-combined` 并启用手册优先，无需试用开关。拾忆使用 8001 端口。原 Web 入口仍默认关闭长期记忆。详见[切换配置与回滚](docs/customer_memory_v2.md#切换配置与回滚)和[普通会话与发布验收](docs/P34普通会话与发布验收.md)。

检索 Web 服务接入现有 FastAPI：`GET /chat.html`（兼容 `/query.html`）、`POST /query`、`GET /stream/{session_id}`、`GET/DELETE /history/{session_id}`、`GET /health`。提交使用 `query/is_stream/session_id`，流式请求立即返回并订阅 SSE，非流式请求等待完整结果。默认 live 模式，缺少 MongoDB 配置时拒绝启动真实任务；`QUERY_EXECUTION_MODE=stub` 可显式启用骨架测试。意图确认与改写、普通向量、HyDE、百炼 MCP 联网、RRF、Rerank 和答案输出已接通并通过真实联调，图谱仍为跳过占位。

默认访问 `http://127.0.0.1:8000/chat.html`；配置、单 worker 运行约束和验证方式见 [检索Web接入](docs/297_检索Web服务整体接入.md)。MongoDB 只部署到 Linux 服务器 Docker，本机仅使用 Python 驱动连接，部署流程见 [MongoDB服务器安装](docs/330_MongoDB服务器部署.md)。

六类接口的早期验收见 [接口最终验收](docs/335_六类接口与MongoDB最终验收.md)。当前查询全链路及多轮追问的最新验证见 [轻量意图与真实查询验收](docs/471_轻量意图与真实查询全链路验收.md)。

意图节点只保存已确认商品与单个待澄清问题：结合历史改写问题，商品按标准名、别名、BGE混合检索对齐；不确定时追问，回复候选序号后继续原问题。问候直接回复，明确新话题清除旧商品范围。快照与助手回答同次幂等写入MongoDB，服务重启可恢复；未引入完整客服Flow栈。入口见 [意图确认节点](docs/458_node_item_name_confirm_意图节点.md)，参数使用 `INTENT_LLM_*`、`INTENT_ITEM_MIN_SCORE` 和 `INTENT_ITEM_MIN_MARGIN`。

百炼 MCP 联网节点严格使用 `rewritten_query`，空值立即结束；实际接入 EnhancedSearch Streamable HTTP 的 `search_pro`，参数为 `{"query": query}`。返回 `web_search_docs`（标题/链接/摘要），同时提供现有检索流程需要的统一证据；包含总时限、临时错误重试、等待日志及连接清理。配置与独立验证见 [联网搜索](docs/382_联网搜索配置与验证入口.md)，真实验证记录见 [MCP 验收](docs/383_联网搜索节点验收.md)。

查询主图由 `kb/query_process/main_graph.py` 的 `build_query_graph()` 注册10个节点，按问题选择路线：澄清/前置回答直达输出；普通问题保持原8节点路线，并行执行问题向量、HyDE、联网搜索，图谱明确跳过。RRF只融合两路向量结果；重排等待RRF与Web，随后进入异步答案节点。原 `create_query_graph()` 仍仅初始化与注册。离线路由验证为 `.venv/Scripts/python.exe -X utf8 tests/check_query_graph.py`；真实查询验证入口为 `tests/check_query_intent_live.py`。

多目标问题增加 `node_query_plan` 与 `node_execute_query_plan`：最多3个子问题、同时执行2个、依赖最多2层；每题隔离执行检索→RRF→Rerank，再统一生成答案。后续问题的条件必须来自前置检索原文，证据不足时明确保留缺口。前端显示每题进度，MongoDB仍只保存本轮原问题和一个最终回答。说明、限制与验收记录见 [多步查询实现与验收](docs/514_多步查询实现与验收.md)。规划可用 `QUERY_PLAN_ENABLED=false` 关闭，默认执行预算90秒；独立验证入口为 `tests/check_query_plan.py`、`tests/check_multiquery_execution.py`、`tests/check_multiquery_answer.py` 和 `tests/check_multiquery_live.py`。

RRF 按 `weight / (60 + 排名)` 默认同权融合普通向量与 HyDE，路内重复只计一次，跨路按集合与主键合并，默认返回 Top10。参数可由环境或 retrieval_plan 覆盖，返回 `rrf_chunks` 及兼容下游的 `retrieved_chunks`，两份列表相互隔离。步骤与日志见 [RRF 主流程](docs/389_node_rrf_两路向量融合主流程.md)，算法验证入口为 `tests/check_rrf.py`。Web 与图谱不参与本次 RRF 计分。

Rerank 合并本地 RRF 与 Web 候选，使用本地 bge-reranker-v2-m3 单例模型分批评分，按相邻分数断崖动态保留最多10条。返回 `reranked_docs` 及兼容的 `reranked_chunks`，保留正文、来源与原阶段分数。默认每批4条、评分输入最长1024 token；截断只作用于模型输入。步骤和参数见 [Rerank 主流程](docs/412_node_rerank_三阶段主流程.md)。已通过34组离线检查及真实召回→模型评分链路验证，12条候选最终保留7条；结果与日志见 [Rerank 验收](docs/414_Rerank三阶段实现与验收.md)。离线入口为 `tests/check_rerank.py`。

答案节点支持前置答案直出、问题/历史/商品/证据 Prompt、真实流式与非流式生成、Markdown 图片提取、Mongo 幂等存档和单次 FINAL。Web 路径先预检最终事件容量、再存档并推送，图片同时提供 `image_urls` 与兼容的 `images`。模型默认复用共享文本模型配置，可通过 `ANSWER_LLM_*` 覆盖。实现见 [答案输出节点](docs/428_node_answer_output_答案输出主流程.md)；84组离线检查及真实模型+远程Mongo两种模式通过，记录见 [答案验收](docs/429_答案输出节点实现与验收.md)。

查询开发第一步的 14 个基础节点骨架保留在 `kb/query_process/nodes.py`，当前主图使用后续按指定名称注册的10个独立节点，每次按分支执行。早期骨架说明及验证方式见 [节点骨架清单](docs/279_查询节点骨架清单与独立验证.md)。

查询流程状态按“澄清/主体确认 → 问题向量、HyDE、网络搜索、知识图谱召回 → RRF → Rerank → 回答”的目标设计扩展，支持多来源证据、阶段分数隔离和回答引用。流程及字段对应见 [查询流程图与状态](docs/258_查询流程图与状态对应.md)；状态支持的方向不代表当前主图已接入全部方向。

检索共享状态：`RetrievalGraphState` 与 `WorkflowState` 为同一类型，包含原问题、改写问题、历史对话、主查询双向量、分方向检索结果及汇总切片。各路结果支持 LangGraph 并行局部合并；问题向量、HyDE 与联网节点按同一证据合同返回。字段与使用约定见 [检索共享状态](docs/253_检索共享状态WorkflowState.md) 和 [联网状态关系](docs/381_联网结果共享状态与主图关系.md)，离线验证入口为 `tests/check_retrieval_state.py`。

完整主图调用和验收入口为 `main_graph.py`，默认开启所有已实现节点，并保存逐节点日志及 `main_graph_report.json`。使用现有 `.env`：

```powershell
.venv/Scripts/python.exe -X utf8 main_graph.py "E:/BaiduNetdiskDownload/迅饶网关与小米产品通讯配置说明.pdf"
```

此次真实全流程耗时116.5秒，20张图片、34个切片完成处理、双向量入库、版本发布、回读和混合检索。详细日志及说明见 `docs/208_main_graph_真实全流程验收.md`。主图离线测试：`.venv/Scripts/python.exe -X utf8 tests/check_main_graph.py`。下文的35片报告是此前复用固定向量的入库专项测试；新全流程重新生成图片摘要后重新切分，不固定要求35片。

已实现任务分发、PDF 结构化解析、Markdown 读取，以及可选的图片理解、MinIO 上传、文档切分和主体识别节点。主体及商品名增强后的切片均支持本地 BGE-M3 双向量。独立入库节点使用 AutoID 集合，成功后将 Milvus 整数 ID 回填到 chunks[].pk，chunk_id 始终为源字符串编号，source_chunk_id 作为兼容字段。35 个真实切片已完成回填、重复导入、全文字段及双向量回读和混合检索验收，见 `docs/186_AutoID核心节点修改与真实验收.md`。查询侧轻量意图业务已接通，图谱查询后续实现。

现已使用 **LangGraph 1.2.11**。`StateGraph(WorkflowState)` 定义共享逻辑状态，各节点返回字段更新，由框架合并；条件边选择文件分支，编译后执行。后续需要的状态字段再按需添加。

当前 `node_import_milvus` 采用版本发布：全量预检 → 连接和集合准备 → 写入新候选版本并回填自增 ID → 强一致回读 → 保存备份 → SQLite 原子切换生效版本。发布前失败保留旧生效数据，项目混合检索自动过滤未发布版本。输入仍须包含希望保留的全部同名商品切片。当前代码使用 `zhanggui_chunks_bge_m3_auto_v3`：前四列为 `pk/file_title/item_name/content`，原 v2 集合保留。详情见 `docs/223_v3业务列结构与状态变更验收.md`。35 片真实故障测试和使用边界见 `docs/199_版本发布故障恢复验收.md`。

版本表默认 `.local/milvus_versions.sqlite3`，必须持久保留并备份；本机所有应用进程共享该文件，多台应用服务器需要共享事务数据库。旧版本至少保留 `MILVUS_VERSION_RETENTION_SECONDS=3600` 秒，下次导入时尝试清理；没有后台定时任务。Attu/原生 SDK 会看到保留的物理版本，应用检索须通过项目 `hybrid_search` 封装。备份 JSON 中的 `prepared` 表示发布前候选，最终生效状态以版本表为准。

```mermaid
flowchart LR
    A[START] --> B[任务分发]
    B -->|Markdown| C[Markdown 读取]
    B -->|PDF| D[PDF 解析]
    C --> E{启用图片处理?}
    D --> E
    E -->|是| F[图片摘要与 MinIO 上传]
    E -->|否| G{启用文档切分?}
    F --> G
    G -->|是| H[按标题、段落和句子切分]
    G -->|否| I[END]
    H --> J{启用主体识别?}
    J -->|否| I
    J -->|是| K[主体识别与双向量生成]
    K --> L[node_import_milvus 入库与旧片清理]
    L --> I
```

## 当前可用状态

- MinerU **4.0.11** 已在服务器 `129.211.164.73` 的 Docker 中运行。
- 服务器为 8 核、32 GiB、无独立 GPU，默认使用 CPU **basic** 档位，不再默认请求 standard。
- 本机直接调用 MinerU HTTP API，保留 Bearer API Key 鉴权；PDF 正文和图片资源下载到项目 `outputs`。
- 当前客户端已切换为 `http://129.211.164.73:8000`，2026-10-10 新地址的 MinerU 与 MinIO 健康检查已通过；此前完成真实两页 PDF 解析及无密钥访问任务返回 401 的验证。
- API 直连验收记录见 `docs/26_MinerU_API直连验收.md`；之前的安装记录见 `docs/19_部署与真实验收结果.md`。

## 本机运行

要求 Python **3.11+**，当前本机为 3.12。轻量客户端依赖：

```powershell
python -m pip install -r requirements.txt
```

根目录 `.env` 已配置服务器 API 地址和原有密钥，服务器端口调整已完成，可直接运行，不需要启动隧道。

运行 PDF：

```powershell
python main.py output/pdf/mineru_smoke.pdf
python main.py "资料/门店手册.pdf" --timeout 1800
```

运行 Markdown：

```powershell
python main.py "资料/制度.md"
```

Markdown 分支不连接服务器。成功后打印本机 Markdown 路径和资源目录。

## 图片理解与 MinIO 上传

图片摘要默认 2 张并发，`VL_CONCURRENCY` 可设为 1–3（1 为串行）。`VL_RPM` 独立控制同进程同接口模型的请求节奏，重试也计入配额。线程独立复用连接，全部摘要成功后再上传保存。配置及离线验证见 [图片摘要并发说明](docs/250_图片摘要并发配置与验证.md)。常驻 Web 服务需重启才能加载新代码。

图片节点当前使用 qwen3-vl-plus，已为说明书中的 20 张图片生成摘要，MinIO 上传及签名读取验证通过，见 [最新全流程验收](docs/158_PDF全流程真实测试报告.md)。2026-10-10 已按用户要求将 .env 中的 VL_MODEL 正式切换为新模型，后续运行无需临时覆盖。

```powershell
python -m pip install -r requirements-images.txt
python main.py "outputs/pdf_jtc0tvo2/document/markdown.md" --process-images
```

这条命令复用已解析的说明书，扫描本地图片、去重、限流生成中文摘要、上传 MinIO，将 URL 和摘要写入原文同目录 `new.md`。只有新结果保存成功后，才按该文档上一次清单清理旧对象；原始正文和本地图片保留。无本地图片时直接返回原文。

本次 MinIO 部署使用私有桶，生成默认 7 天有效的签名图片链接；到期需重新生成链接或重新处理原文，不是永久公开 URL。服务器部署目录 `/home/ubuntu/zhanggui-minio` 与 MinerU 分开。

默认不开启图片处理；开启后 Markdown 分支也会调用视觉模型和 MinIO。完整使用方式见 [图片处理说明](docs/44_图片处理使用说明.md)，逐函数说明见 docs/28–40。

## 配置

主体识别可用 `--recognize-item` 启用（自动先切分），识别名称回写共享状态和切片元数据，保存新的切片 JSON。缺少向量或数据库配置时明确显示 `pending_config`，不会伪报入库成功。详见 [主体识别说明](docs/102_主体识别使用与待补配置.md)。

本机 BGE-M3 / Milvus Python 依赖安装在 `.venv`，运行时使用 `.venv/Scripts/python.exe`。依赖列表为 `requirements-embedding.txt`，见 [环境安装说明](docs/81_Python向量依赖安装.md)。

Milvus 2.6.17 + Attu 2.6.3 已在129.211.164.73部署，2026-10-10公网REST鉴权、PyMilvus连接、Dense/Sparse检索及幂等写入验证通过。Attu地址 http://129.211.164.73:3000，密码见本机.local/milvus-login.txt。详见 [实际验收](docs/128_Milvus与Attu实际验收.md)。

文档切分可以独立运行，不重复调用视觉模型或上传图片：

```powershell
python main.py "outputs/pdf_jtc0tvo2/document/new.md" --split-document --file-title "迅饶网关与小米产品通讯配置说明"
```

同时传入 `--process-images --split-document` 时，流程先处理图片，再切分。默认目标为每片 1,200 字符、最小 200 字符，可用 `--chunk-size`、`--chunk-min-size` 调整；完整结构不会为了长度被强行截断。结果保存到独立的 `outputs/split_*/chunks.json`。使用说明见 [切分接入说明](docs/65_文档切分工作流接入.md)。

根目录 `.env` 保存 `MINERU_API_URL`、`MINERU_API_KEY`、`MINERU_TIER`。参考 `.env.example`，不要提交真实密钥。系统环境变量优先。

- `--api-url`：覆盖服务器地址。
- `--tier basic`：CPU 默认档位。
- `--local`：显式使用本机 MinerU，只有此模式需要 `requirements-pdf.txt` 和本地模型。
- `--tier standard`：目标引擎及模型准备好后才能使用；当前服务器仅部署 Basic，会拒绝 Standard。

部署配置发布服务器 TCP 8000 端口，云安全组建议仅放行调用端的公网 IP。当前 HTTP 直连不加密传输；需要加密时可将地址改为配置好证书的 HTTPS API。

## 文件与说明

| 文件 | 用途 |
| --- | --- |
| state.py | 统一的 WorkflowState 状态定义 |
| nodes.py | 输入检查、任务分发、Markdown 读取、PDF 解析 |
| workflow.py | StateGraph、条件边、compile 和 invoke |
| mineru_api.py | 上传、提交任务、等待、下载结果 |
| image_processing.py | 图片扫描、令牌桶、视觉摘要、MinIO、备份与清理 |
| kb/import_process/node_document_split.py | 标题分层、段落/句子细分、短片合并、元数据及 JSON 保存 |
| main.py | 配置读取与运行入口 |
| deploy/ | Docker 服务配置 |
| docs/ | 逐函数说明、LangGraph 状态与条件边、部署和验收记录；25 为 API 直连步骤 |

每个业务函数均有独立说明，现有函数的调整另见 `docs/15_basic默认档位与入口调整.md`。

## 在 Python 中连接节点

```python
from state import WorkflowState
from workflow import build_workflow

state = WorkflowState(source_path="资料/制度.md")
graph = build_workflow()
result = graph.invoke(state)
print(result["markdown"])
```

WorkflowState 是 TypedDict，执行结果按字典读取。共享逻辑状态不等于共享同一个 Python 对象，节点不会原地修改传入字典。可用 `graph.stream(state, stream_mode="updates")` 查看实际节点更新。

简便入口为 `from workflow import run_initial_nodes`。直接构图解析 PDF 时，需显式传入 api_url、api_key 等配置；main.py 负责从 .env 读取，原命令行用法保持不变。

主体识别入口要求 chunks/file_title/task_id，按“输入 → 上下文 → 模型识别 → 回填 → 双向量 → Milvus”执行。
完整图分发节点自动生成或保留 task_id；独立调用需显式提供。ImportGraphState 与 WorkflowState 为同一类型；每片顶层新增 item_name 和 task_id，节点返回局部更新。
示例见 [主体入口说明](docs/97_node_item_name_recognition_节点入口.md)，验证见 [入口验收](docs/155_主体入口与任务状态验收.md)。

## 验证

图片与切分的真实集成测试（需已配置 `.env`，会调用视觉模型并上传测试图片）：

```powershell
python tests/integration_md_img_split.py --live
```

默认使用 `tests/fixtures/md_img_split.md`，也可用 `--md` 指定含本地图片的原始 Markdown。测试验证 `node_md_img` 导入、图片摘要与 MinIO 链接、共享状态衔接、切片完整性和 JSON 备份，结果独立保存至 `outputs/integration/`。详见 [集成测试入口](docs/77_integration_main_测试入口.md)。

2026-10-09 已在新公网地址完成真实联调：2 次图片引用去重为 1 张，摘要及上传成功，远程读取哈希一致，生成 3 个切片并完整还原处理后的正文。详见 [真实联调记录](docs/79_图片与切分真实联调记录.md)。

关键节点默认输出进度、耗时和失败位置，并保存到 `outputs/logs/workflow_*.log`。使用 `--log-level DEBUG` 查看逐章节细节；用 `--log-file "outputs/logs/test.log"` 指定日志文件。Python 调用需先执行 `configure_logging()`，详见 [日志使用说明](docs/72_关键节点日志与测试用法.md)。后续节点的日志和逐函数说明要求已写入 `AGENTS.md`。

```powershell
python tests/check_nodes.py
python tests/check_api.py
python tests/check_state.py
python tests/check_images.py
python tests/check_minio_deploy.py
python tests/check_split.py
python tests/check_logging.py
python tests/check_integration_runner.py
python tests/check_items.py
```

共 49 组本地行为检查，其中图片节点 11 组、部署验证 3 组、文档切分 8 组、日志验证 4 组、集成测试脚本离线检查 4 组。真实服务测试需另行运行，离线通过不代表服务连通。此前已完成真实服务器验证：MinerU 解析、视觉模型摘要、MinIO 上传、签名读取及删除。说明书的 20 个图片链接均逐一读取并核对哈希；文档已切成 34 片，并验证能完整还原 17,738 字符原文，见 `docs/67_文档切分实际验收.md`。

服务器部署目录为 `/home/ubuntu/zhanggui-mineru`，维护方式见 `docs/09_Docker部署逻辑.md`。

## Milvus 全局客户端与混合检索

`from kb.milvus_client import milvus_client` 获取全局管理器。首次使用建立连接，后续复用；支持构建 Dense/Sparse 请求及 WeightedRanker 加权搜索。BGE-M3 请求自动使用现有集合的 IP/IP 指标，服务失败返回 None，无命中返回 `[[]]`。

逐函数说明与可复制示例见 [全局客户端使用说明](docs/130_Milvus全局客户端与使用说明.md)，离线及服务器验证见 [混合检索验收](docs/145_Milvus客户端与混合检索验收.md)。此处提供独立检索工具，后续节点按需调用。

公共字符串过滤工具位于 `kb/milvus_filters.py`：`escape_milvus_string`、`validate_milvus_field_name`、`build_milvus_string_eq_filter`、`build_milvus_string_in_filter`。后续节点统一复用，详见 [字符串转义与验证说明](docs/146_escape_milvus_string_字符串转义.md)。


## Web 文件导入服务

按教案实现三个接口：`GET /import.html`、`POST /upload`（multipart字段`files`）和 `GET /status/{task_id}`。复用现有主图与 `.env` 中的 v3 集合配置，支持多文件、后台处理、进度轮询和脱敏日志。

```powershell
uv pip install --python .venv/Scripts/python.exe -r requirements-web.txt
.venv/Scripts/python.exe -X utf8 -m kb.web.file_import_service
```

打开 `http://127.0.0.1:8000/import.html`；API文档为 `/docs`。内存任务表只支持单worker，服务重启后任务状态不保留。详见 [Web接口与验收](docs/246_Web导入服务接口与验收.md)。

## 查询页面与 MongoDB 历史

同一 Web 服务提供 `/chat.html`、`POST /query`、`GET /stream/{session_id}`、`GET/DELETE /history/{session_id}` 和 `/health`。根目录 `.env` 配置服务器 MongoDB，数据库 `zhanggui`、集合 `kb002`；电脑仅使用客户端驱动。

通用工具 `kb/history.py` 提供 `MongoHistoryStore`。`query_service.py` 读取历史并保存原问题，意图确认节点回填同轮的改写问题与主体名称；按会话、轮次和角色去重，实际存储 `text` 与毫秒整数 `ts`。客户端由 Runtime 注入，所有业务节点仍共享 WorkflowState。详见 [历史调用链](docs/349_kb002_Web与确认节点调用链.md)。

历史保存已实现；查询侧主体识别/对齐、意图改写仍是骨架。普通向量、HyDE、联网、两路向量 RRF、Rerank 和最终回答已提供独立业务实现。历史离线验证使用 `tests/check_history_tools.py`、`tests/check_query_history.py` 和 `tests/check_node_confirmation_history.py`；服务器实测使用 `tests/check_query_history_remote.py`，只清理该测试新建的随机会话。
