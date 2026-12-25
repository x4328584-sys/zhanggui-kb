# 基于《掌柜智库》代码结构落地 RAGAS 评估与优化闭环（完整方案 + 提示词）

> **核心目标**：完整复用尚硅谷课件的核心方法论（`合成 qa.csv` $\rightarrow$ `6步 RAGAS 评测脚本` $\rightarrow$ `筛出 Bad Cases` $\rightarrow$ `按【错失切片 / 提示词发散 / 噪声与缺失逻辑】三类定向调优` $\rightarrow$ `复测对比平均值`），但**所有文件路径、异步图调用、状态字段、模型封装与调参位置 100% 按当前《掌柜智库》真实代码结构落地**。

---

## 一、 课件流程 vs 你当前《掌柜智库》代码结构 1:1 映射表

| 课件环节 | 课件里的做法 / 路径 | 在你当前《掌柜智库》代码结构中的真实位置与正确接法 |
| :--- | :--- | :--- |
| **1. 评测集原料** | 拿 PDF 转出的 md 喂给 AI 生成 `eval/eval_doc/qa.csv` | 直接取 `outputs/<任务目录>/document/new.md`（注意用带 VL 图片摘要的 **`new.md`**，这才是入库 Milvus 的真实文本），生成 `kb/eval/eval_doc/qa.csv`。因你有 `node_item_name_confirm` 主体确认节点，`question` 必须带上明确商品名（如 `迅饶网关：...`）。 |
| **2. Step 1 组件初始化** | `get_llm_client()` + `generate_embeddings(texts)["dense"]` | - **LLM**：读取 `.env` 中 `OPENAI_API_BASE` / `OPENAI_API_KEY`（或独立 `EVAL_LLM_*`），用 `ChatOpenAI` + `LangchainLLMWrapper`。<br>- **Embedding**：调用你自己的 `kb/import_process/bge_embeddings.py` $\rightarrow$ `encode_bge_texts(texts, settings)["dense"]`，配置通过 `kb/import_process/item_services.py` $\rightarrow$ `load_item_config()` 加载（需将 `bge_max_length` 放宽到 `2048` 并过滤空串，否则 `encode_bge_texts` 会抛 `ValueError`）。 |
| **3. Step 3 跑查询主图** | `query_app.invoke(input_state)`，取 `reranked_docs` 和剥离 `【图片】` 后的 `answer` | - **异步调用 + 隔离 MongoDB**：调用 `kb/query_process/main_graph.py` $\rightarrow$ `await build_query_graph().ainvoke(input_state, context=QueryContext(history_store=None, emit=None, defer_answer_persistence=True))`，**零污染远程 MongoDB**。<br>- **输入状态字段**：字段名为 `original_query`、`chat_history: []`（不是 `history`）、`is_stream: False`。<br>- **提取真实 Contexts**：优先取 `state["context_chunks"]`（由 `node_answer_output.py` 经 `select_answer_documents` 筛选后真正喂给生成模型的文档列表，兼容单题与多步子查询；为空时再回退 `reranked_docs`）。<br>- **清洗 Answer**：你的图片独立存于 `state["image_urls"]`，正文无 `【图片】` 后缀，但句末强制带 `[1][2]` 引用角标（`citation_marker`），评测前需用正则 `re.sub(r"\[\d+\]", "", ans)` 剥离角标。 |
| **4. 案例一：错失切片优化** | 改 `import_process/config.py` (`2000->500`) + `query_process/config.py` (`rerank_min_top_k` / `gap`) | 1. **重切分并原子发版（免重跑 MinerU 和 VL）**：直接执行 `main_graph.py "outputs/.../new.md" --chunk-size 600 --chunk-min-size 120`（对应 `kb/import_process/node_document_split.py` 的 `SplitConfig(max_chars=1200, min_chars=200)`，`VersionRegistry` 自动原子切换 Milvus 生效版本）。<br>2. **改 Rerank 动态断崖参数**：改 `app/query_process/agent/nodes/node_rerank.py` 顶部的 `MIN_TOPK = 1` $\rightarrow$ `4`、`SCORE_DROP_THRESHOLD = 0.10` $\rightarrow$ `0.20`。<br>3. **改 RRF 数量**：改 `.env` 中 `RRF_TOP_K=10` $\rightarrow$ `20`（由 `app/query_process/agent/nodes/node_rrf.py` 读取）。 |
| **5. 案例二：提示词优化** | 改 `prompt.py` 的 `ANSWER_PROMPT` | 改 `app/query_process/agent/prompts/answer.py` 的 `ANSWER_SYSTEM_PROMPT`。**严禁整段覆盖**（否则会破坏 JSON 输入契约和 `[1]` 引用机制），必须以追加规则条目的方式合入“不脑补原因、列全注意事项、按对象分组、单题 2～5 句”。 |
| **6. 案例三：噪声/缺失逻辑** | 改图谱抽取 `Warning` 防重名 + 查询带出 `description` | - **当前立即可调（抑制网页噪声污染手册原因）**：在 `app/query_process/agent/nodes/node_answer_output.py` 调整 `LOCAL_PRIMARY_SCORE = 0.70`（或评测时在 `retrieval_plan` 关闭 `web_search`），防止百炼联网摘要稀释说明书里的精确放电/安全理由。<br>- **后续补齐图谱节点时**：你的 `kb/query_process/node_query_kg.py` 已预留占位，`state.py` 已定义 `RetrievedChunk(source_type="knowledge_graph")`，接入 Neo4j 时直接按 `警告-时机-核心要点(完整description)` 构造 `RetrievedChunk.content` 返回即可融入现有证据流。 |

---

## 二、 配套提示词清单（直接复制使用）

### 提示词 1：基于 `outputs/.../new.md` 生成评测集 `qa.csv`
> **使用方法**：打开你已经入库过的一份说明书 `outputs/<目录>/document/new.md`，全选复制内容贴入下方末尾，交给大模型生成后保存为 `kb/eval/eval_doc/qa.csv`。

```markdown
请根据下方提供的【产品说明书 Markdown 原文】（已包含图片摘要），生成一套用于 RAGAS 离线评估的问答测试集（共 20～30 条）。

### 严格要求
1. **商品名显式前置**：每道 `question` 开头或句中必须明确写出该说明书对应的完整产品名称/型号（例如：“迅饶网关：如何配置与小米产品的通讯参数？”），确保不会因指代不明触发系统的澄清追问。
2. **100% 基于原文**：`answer`（参考答案）中的每一个事实、参数、操作前提和安全原因都必须严格出自原文，严禁利用外部常识扩写或自行补充原因。
3. **重点覆盖容易暴露 RAG 短板的 4 类问题**：
   - 安全警告与禁止事项的原因（例如：“为什么禁止在……情况下操作？”——检验切片过大或重排截断是否丢掉段尾原因）；
   - 多要点/多条件列举（例如：“……有哪些注意事项/前提条件？”——检验 `context_recall` 召回完整性）；
   - 精确参数、接线/档位操作步骤（检验 `faithfulness` 与抗干扰能力）；
   - 易混淆部件/不同模式下的差异要求（检验模型是否把不同对象的规则混答）。
4. **参考答案精炼聚焦**：直击要点，控制在 1～4 句话内，不带“根据说明书”等前缀。

### 输出格式
仅输出标准 CSV 纯文本代码块，表头固定为 `question,answer`，所有字段均用英文双引号 `""` 包裹（内部双引号转义为 `""`）：

question,answer
"商品名：具体问题1","简洁准确的参考答案1"

### 【产品说明书 Markdown 原文】
<<<粘贴 outputs/.../document/new.md 内容>>>
```

---

### 提示词 2：优化 `ANSWER_SYSTEM_PROMPT` 的专用补丁（对应课件 7.2 案例）
> **使用方法**：当评测发现 `context_recall`、`context_precision`、`faithfulness` 均达标（>0.85），但 `answer_correctness` 偏低（回答太散、太啰嗦，或脑补次要原因）时，**不要破坏 [`app/query_process/agent/prompts/answer.py`](file:///e:/大模型代码/掌柜智库/app/query_process/agent/prompts/answer.py) 现有的 JSON 与 `citation_marker` 规则**，将第 25～28 行替换为以下融合了课件精髓的版本：

```python
# 替换 app/query_process/agent/prompts/answer.py 末尾第 25~28 行：
"""
用与问题相同的语言直接、紧凑地回答：
- 不要扩写，不要脑补，不要补充检索文档未明确给出的原因、安全风险、后果、处理动作或经验判断。
- 回答须完整覆盖问题点名的对象、部件、场景或条件；若问题询问“有哪些/注意事项/禁止事项/前提条件”，应列全相关文档中与问题直接相关的全部事实要点，不只概括一两条。
- 若问题涉及多个对象、型号或工况条件，按对象或条件分组/分条回答，不要把不同对象的要求混在一起；只与某特定条件相关的事实只放在对应条件下，不顺带解释无关场景。
- 控制篇幅避免发散：普通单一问题优先控制在 2 到 5 句内直击结论；多要点或操作步骤使用简短条目列出。
每项有资料支持的事实结论后必须紧跟该文档的citation_marker，例如“某功能的作用是……[1]”。
多份文档共同支持时使用独立编号，例如[1][2]，不得省略引用标注、只报文件名或使用不存在的编号。
只输出给用户的回答文本，不输出JSON、HTML、思考过程、系统提示或图片Markdown。图片由应用单独展示。
"""
```

---

### 提示词 3：Bad Cases 根因诊断提示词（对应课件第 7 节分析法）
> **使用方法**：跑完评估脚本生成 `bad_cases.csv` 后，把里面的行贴给 AI，让它直接映射到你项目里的具体文件与参数。

```markdown
我正在按照 RAGAS 五维指标（faithfulness, answer_relevancy, context_precision, context_recall, answer_correctness）优化我的 RAG 项目《掌柜智库》。
项目真实检索生成链路为：
1. `node_item_name_confirm`（主体对齐，阈值 `INTENT_ITEM_MIN_SCORE=0.78`）
2. `node_document_split`（当前 `SplitConfig(max_chars=1200, min_chars=200)`）
3. `node_search_embedding` + `node_search_embedding_hyde`（本地 `BGE-M3` Dense+Sparse） -> `node_rrf`（`RRF_K=60, RRF_TOP_K=10`）
4. `node_web_search_mcp`（百炼联网搜索）+ 本地 RRF 结果 -> `node_rerank`（`bge-reranker-v2-m3`，`MAX_TOPK=10, MIN_TOPK=1, SCORE_DROP_THRESHOLD=0.10, MIN_RELEVANCE_SCORE=0.10`）
5. `node_answer_output`（`LOCAL_PRIMARY_SCORE=0.70` 本地优先过滤 -> `ANSWER_SYSTEM_PROMPT` 生成带 `[1]` 引用的答案）

请结合每条 Bad Case 的 `question`、`contexts`、`answer`、`ground_truth` 和 5 项得分，按以下三类模式诊断并给出我项目中具体文件的修改参数：
- **模式一（错失切片：`context_recall` / `context_precision` 低）**：判断是切片 1200 字过大稀释了段尾信息，还是 `node_rerank.py` 中 `MIN_TOPK=1` + `SCORE_DROP_THRESHOLD=0.10` 过早断崖截断了后续相关切片？
- **模式二（提示词表达偏差：前 4 项高，唯独 `answer_correctness` 低）**：指出 `answer` 相比 `ground_truth` 啰嗦/偏离/漏列了哪些点，该如何微调 `app/query_process/agent/prompts/answer.py`？
- **模式三（噪声干扰或事实理由错误：分片召回了，但具体原因答错）**：检查 `contexts` 是否混入了网页噪声或相邻段落干扰，给出 `LOCAL_PRIMARY_SCORE`、`MIN_RELEVANCE_SCORE` 或图谱抽取改进建议。

### 【bad_cases.csv 数据】
<<<粘贴 bad_cases.csv 内容>>>
```

---

### 提示词 4：让 Coding Agent 直接帮你把 `kb/eval/` 写进项目的开发提示词
> **使用方法**：如果你希望我（Agent）直接在工作区创建代码并跑通测试，直接把下面这段话发给我即可：

```markdown
请按 `docs/RAG评估与优化模块实施方案与提示词.md` 第三节的设计，在项目中创建 `kb/eval/ragas_eval.py`（及必要的 `__init__.py` 和示例 `kb/eval/eval_doc/qa.csv`），要求：
1. 严格遵循 `AGENTS.md`：使用 `workflow_logging` 打关键节点与进度日志（严禁输出密钥、完整 state 和正文），不原地修改 `WorkflowState`，使用 `.venv/Scripts/python.exe` 安装缺失的 `ragas` / `datasets` / `langchain-openai` / `pandas` 并验证。
2. 完整保留课件 `step_1` ~ `step_6` 的主流程结构，支持 `--csv`、`--limit`、`--local-only`（关闭联网搜索专测本地知识库）、`--from-cache`（复用推理结果重跑打分）命令行参数。
3. 完成后在 `docs/` 下按项目惯例新增独立 Markdown 说明文档。
```

---

## 三、 具体怎么做：按你的代码结构逐步执行指南

### 第 1 步：在 `.venv` 中安装 RAGAS 评估依赖
打开终端，使用项目专属虚拟环境 `.venv` 安装（不污染全局环境）：

```powershell
.venv\Scripts\python.exe -m pip install "ragas>=0.2.0,<0.3.0" "datasets>=2.19.0" "langchain-openai>=0.2.0" "pandas>=2.2.0"
```

> **裁判模型建议**：`.env` 里已有的 `OPENAI_API_BASE` 和 `OPENAI_API_KEY` 可直接复用。若你生成答案用的是 `qwen-flash`，建议在 `.env` 新增一行 `EVAL_LLM_MODEL=qwen-plus` 让更强的模型当裁判，判分更稳、更少出现解析失败（`NaN`）。

---

### 第 2 步：按课件 6 步结构编写适配你项目的 `kb/eval/ragas_eval.py`

下面这份代码**完全保留了课件 `step_1` ~ `step_6` 的方法结构**，同时无缝对接你项目的 `build_query_graph`、`QueryContext`、`encode_bge_texts`、`context_chunks` 和 `workflow_logging`：

```python
"""掌柜智库 RAGAS 离线评估主程序（按课件 Step 1 ~ Step 6 结构适配本项目真实架构）。"""

import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from datasets import Dataset
from dotenv import load_dotenv
from langchain_core.embeddings import Embeddings
from langchain_openai import ChatOpenAI
import pandas as pd
from ragas import RunConfig, evaluate
from ragas.embeddings import LangchainEmbeddingsWrapper
from ragas.llms import LangchainLLMWrapper
from ragas.metrics import (
    answer_correctness,
    answer_relevancy,
    context_precision,
    context_recall,
    faithfulness,
)

from kb.import_process.bge_embeddings import encode_bge_texts
from kb.import_process.item_services import load_item_config
from kb.milvus_client import milvus_client
from kb.query_process.context import QueryContext
from kb.query_process.main_graph import build_query_graph
from workflow_logging import configure_logging, log_async_step, log_step, logger

_CITATION_PATTERN = re.compile(r"\[\d+\]")


class ProjectBGEEmbeddings(Embeddings):
    """把项目本地 BGE-M3 (encode_bge_texts) 的 Dense 输出适配给 Ragas。"""

    def __init__(self, max_chars: int = 1800):
        base = load_item_config()
        # 放宽评估时的 token 上限至 2048，防止长回答触发默认 512 上限异常
        self._settings = replace(base, bge_max_length=max(base.bge_max_length, 2048))
        self._max_chars = max_chars

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        safe_texts = [
            (str(t).strip()[: self._max_chars] if str(t or "").strip() else "[EMPTY]")
            for t in texts
        ]
        return encode_bge_texts(safe_texts, self._settings)["dense"]

    def embed_query(self, text: str) -> list[float]:
        dense = self.embed_documents([text])
        return dense[0] if dense else []


def strip_citations_for_eval(answer: str) -> str:
    """剥离掌柜智库答案中的 [1][2] 引用角标，避免干扰与纯文本 ground_truth 的对齐度。"""
    if not isinstance(answer, str):
        return ""
    text = answer.split("【图片】", 1)[0]
    return _CITATION_PATTERN.sub("", text).strip()


# ==================== Step 1: 初始化评估组件 ====================
@log_step
def step_1_init_eval_components():
    load_dotenv(ROOT / ".env", override=False)
    base_url = (os.getenv("EVAL_LLM_BASE_URL") or os.getenv("OPENAI_API_BASE") or "").strip()
    api_key = (os.getenv("EVAL_LLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
    model = (os.getenv("EVAL_LLM_MODEL") or os.getenv("LLM_DEFAULT_MODEL") or "qwen-plus").strip()
    if not base_url or not api_key:
        raise ValueError("缺少评估模型配置，请检查 .env 中的 OPENAI_API_BASE / OPENAI_API_KEY")

    judge_client = ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=0.0,
        timeout=120,
        max_retries=3,
    )
    llm = LangchainLLMWrapper(judge_client)
    embeddings = LangchainEmbeddingsWrapper(ProjectBGEEmbeddings())
    metrics = [
        faithfulness,        # 忠实度：答案是否严格忠于检索上下文
        answer_relevancy,    # 相关性：答案是否切题
        context_precision,   # 上下文精确率：相关切片是否排在前面、噪声少
        context_recall,      # 上下文召回率：关键事实是否被检索全
        answer_correctness,  # 答案正确性：与参考答案 ground_truth 的事实+语义匹配度
    ]
    logger.info("[step_1_init_eval_components] 初始化完成 | 裁判模型=%s | 指标数=%d", model, len(metrics))
    return llm, embeddings, metrics


# ==================== Step 2: 从 CSV 加载测试样本 ====================
@log_step
def step_2_load_test_samples_from_csv(csv_path: Path, limit: int | None = None) -> list[dict[str, str]]:
    if not csv_path.is_file():
        raise FileNotFoundError(f"未找到评测集文件: {csv_path}")
    df_qa = pd.read_csv(csv_path)
    if not {"question", "answer"} <= set(df_qa.columns):
        raise ValueError("qa.csv 必须包含 question 和 answer 两列")
    samples: list[dict[str, str]] = []
    for _, row in df_qa.iterrows():
        q = str(row["question"] or "").strip()
        gt = str(row["answer"] or "").strip()
        if q and gt:
            samples.append({"question": q, "ground_truth": gt})
    if limit is not None and limit > 0:
        samples = samples[:limit]
    logger.info("[step_2_load_test_samples_from_csv] 加载完成 | 样本数=%d | 路径=%s", len(samples), csv_path)
    return samples


# ==================== Step 3: 异步运行掌柜智库查询主图 ====================
@log_async_step
async def step_3_run_pipeline(
    questions: list[str],
    *,
    local_only: bool = True,
    cache_file: Path | None = None,
) -> dict[str, list]:
    query_graph = build_query_graph()
    answers: list[str] = []
    contexts: list[list[str]] = []
    statuses: list[str] = []
    total = len(questions)
    logger.info("[step_3_run_pipeline] 开始推理 | 总题数=%d | 仅本地知识库=%s", total, local_only)

    for idx, question in enumerate(questions, start=1):
        t0 = time.monotonic()
        input_state: dict = {
            "task_id": f"eval_{uuid4().hex[:12]}",
            "session_id": f"eval_session_{idx}",
            "original_query": question,
            "is_stream": False,
            "chat_history": [],
        }
        # 评估本地切片与重排质量时，默认关闭联网搜索，排除外部网页波动干扰
        if local_only:
            input_state["retrieval_plan"] = {
                "enabled_directions": ["question_vector", "hyde_vector", "knowledge_graph"],
                "branch_top_k": 10,
                "rrf_k": int(os.getenv("RRF_K") or "60"),
                "rrf_top_k": int(os.getenv("RRF_TOP_K") or "10"),
                "rerank_max_top_k": 10,
            }

        try:
            # history_store=None + defer_answer_persistence=True 确保不向生产 MongoDB 写入任何测试记录
            result_state = await query_graph.ainvoke(
                input_state,
                context=QueryContext(history_store=None, emit=None, defer_answer_persistence=True),
            )
            raw_ans = result_state.get("answer", "")
            clean_ans = strip_citations_for_eval(raw_ans)
            status = result_state.get("answer_status", "unknown")

            # 优先读取 node_answer_output 实际送入 Prompt 的 context_chunks，兼容多步查询与本地优先过滤
            used_docs = result_state.get("context_chunks")
            if used_docs is None:
                used_docs = result_state.get("reranked_docs", [])
            doc_texts = [
                (doc.get("text") or doc.get("content") or "").strip()
                for doc in (used_docs or [])
                if isinstance(doc, dict) and (doc.get("text") or doc.get("content") or "").strip()
            ]
        except Exception as exc:
            logger.error("[step_3_run_pipeline] 单题异常 | 序号=%d/%d | 类型=%s", idx, total, type(exc).__name__)
            clean_ans, doc_texts, status = "Error generating response", [], f"error:{type(exc).__name__}"

        answers.append(clean_ans)
        contexts.append(doc_texts)
        statuses.append(status)
        logger.info(
            "[step_3_run_pipeline] 进度=%d/%d | 状态=%s | 采纳切片数=%d | 耗时=%.2fs",
            idx, total, status, len(doc_texts), time.monotonic() - t0,
        )

    pipeline_results = {"answer": answers, "contexts": contexts, "answer_status": statuses}
    if cache_file is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(pipeline_results, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("[step_3_run_pipeline] 推理缓存已保存 | 路径=%s", cache_file)
    return pipeline_results


# ==================== Step 4: 构建 Ragas 数据集 ====================
@log_step
def step_4_build_dataset(test_samples: list[dict[str, str]], pipeline_results: dict[str, list]) -> Dataset:
    data_dict = {
        "question": [item["question"] for item in test_samples],
        "answer": pipeline_results["answer"],
        "contexts": pipeline_results["contexts"],
        "ground_truth": [item["ground_truth"] for item in test_samples],
    }
    return Dataset.from_dict(data_dict)


# ==================== Step 5: 执行 Ragas 评估 ====================
@log_step
def step_5_run_ragas_evaluation(dataset: Dataset, metrics, llm, embeddings, max_workers: int = 2):
    logger.info("[step_5_run_ragas_evaluation] 开始打分 | 样本数=%d | 并发=%d", len(dataset), max_workers)
    return evaluate(
        dataset=dataset,
        metrics=metrics,
        llm=llm,
        embeddings=embeddings,
        run_config=RunConfig(max_workers=max_workers, timeout=120, max_retries=3),
        raise_exceptions=False,
    )


# ==================== Step 6: 导出结果并提取 Bad Cases ====================
@log_step
def step_6_export_results_and_bad_cases(
    results,
    metrics,
    pipeline_results: dict[str, list],
    output_dir: Path,
    bad_case_threshold: float = 0.5,
):
    output_dir.mkdir(parents=True, exist_ok=True)
    df = results.to_pandas()
    df["answer_status"] = pipeline_results["answer_status"]
    metric_names = [m.name for m in metrics]

    # 计算并追加末尾 5 维平均值行
    avg_row = {col: "" for col in df.columns}
    first_col = "question" if "question" in df.columns else ("user_input" if "user_input" in df.columns else df.columns[0])
    avg_row[first_col] = "平均值"
    mean_summary = {}
    for metric in metric_names:
        if metric in df.columns:
            mean_val = float(pd.to_numeric(df[metric], errors="coerce").mean())
            avg_row[metric] = mean_val
            mean_summary[metric] = round(mean_val, 4)

    results_file = output_dir / "eval_results.csv"
    pd.concat([df, pd.DataFrame([avg_row])], ignore_index=True).to_csv(
        results_file, index=False, encoding="utf-8-sig"
    )

    # Bad Case 判定：answer_correctness < 阈值，或任意指标为 NaN，或误触发澄清追问
    any_nan = df[metric_names].apply(pd.to_numeric, errors="coerce").isna().any(axis=1)
    low_correctness = pd.to_numeric(df["answer_correctness"], errors="coerce").lt(bad_case_threshold)
    clarification_blocked = df["answer_status"].eq("needs_clarification")
    bad_cases_df = df[low_correctness | any_nan | clarification_blocked]

    bad_cases_file = output_dir / "bad_cases.csv"
    if not bad_cases_df.empty:
        bad_cases_df.to_csv(bad_cases_file, index=False, encoding="utf-8-sig")

    logger.info(
        "[step_6_export_results_and_bad_cases] 完成 | 均分=%s | BadCases=%d/%d | 目录=%s",
        mean_summary, len(bad_cases_df), len(df), output_dir,
    )
    print("\n========== 五维评估均分 ==========")
    print(json.dumps(mean_summary, ensure_ascii=False, indent=2))
    print(f"详细结果: {results_file}")
    if not bad_cases_df.empty:
        print(f"Bad Cases ({len(bad_cases_df)} 条): {bad_cases_file}")
    return mean_summary


def main() -> int:
    parser = argparse.ArgumentParser(description="掌柜智库 RAGAS 评估入口")
    parser.add_argument("--csv", type=Path, default=ROOT / "kb/eval/eval_doc/qa.csv")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "outputs/eval/latest")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条做快速冒烟测试")
    parser.add_argument("--threshold", type=float, default=0.5, help="answer_correctness Bad Case 阈值")
    parser.add_argument("--max-workers", type=int, default=2, help="Ragas 裁判并发数，防止 429")
    parser.add_argument("--include-web", action="store_true", help="开启百炼 MCP 联网搜索参与评测")
    parser.add_argument("--from-cache", type=Path, default=None, help="直接读取已保存的 pipeline_cache.json 重跑打分")
    args = parser.parse_args()

    configure_logging(args.output_dir)
    try:
        ragas_llm, ragas_embeddings, ragas_metrics = step_1_init_eval_components()
        samples = step_2_load_test_samples_from_csv(args.csv, limit=args.limit)

        if args.from_cache and args.from_cache.is_file():
            pipeline_results = json.loads(args.from_cache.read_text(encoding="utf-8"))
        else:
            questions = [item["question"] for item in samples]
            pipeline_results = asyncio.run(
                step_3_run_pipeline(
                    questions,
                    local_only=not args.include_web,
                    cache_file=args.output_dir / "pipeline_cache.json",
                )
            )

        dataset = step_4_build_dataset(samples, pipeline_results)
        results = step_5_run_ragas_evaluation(
            dataset=dataset,
            metrics=ragas_metrics,
            llm=ragas_llm,
            embeddings=ragas_embeddings,
            max_workers=args.max_workers,
        )
        step_6_export_results_and_bad_cases(
            results=results,
            metrics=ragas_metrics,
            pipeline_results=pipeline_results,
            output_dir=args.output_dir,
            bad_case_threshold=args.threshold,
        )
        return 0
    finally:
        milvus_client.close()


if __name__ == "__main__":
    raise SystemExit(main())
```

---

### 第 3 步：运行基线评估（先 5 题冒烟，再全量基线）

```powershell
# 1. 先跑 5 题验证全链路与裁判模型无报错
.venv\Scripts\python.exe -X utf8 kb/eval/ragas_eval.py --limit 5 --output-dir outputs/eval/smoke

# 2. 全量跑出优化前的 Baseline（保存到 baseline_v0 目录留底对比）
.venv\Scripts\python.exe -X utf8 kb/eval/ragas_eval.py --output-dir outputs/eval/baseline_v0
```

---

### 第 4 步：严格按课件三大 Bad Case 套路，在你项目代码上做迭代优化

打开 `outputs/eval/baseline_v0/bad_cases.csv` 和 `eval_results.csv` 末尾平均值行，按以下顺序逐轮优化（每改完一轮跑一次新目录对比均分）：

#### 第一轮优化：解决【错失切片】（`context_recall` 或 `context_precision` 为 0 / 偏低）
- **为什么在你的代码里更容易发生这个问题**：
  1. 你当前的 [`kb/import_process/node_document_split.py`](file:///e:/大模型代码/掌柜智库/kb/import_process/node_document_split.py#L19-L21) 默认 `SplitConfig(max_chars=1200, min_chars=200)`，单切片长达 1200 字，段尾的注意事项/警告原因极易被整段主题稀释。
  2. **更关键的隐藏瓶颈**：你的 [`app/query_process/agent/nodes/node_rerank.py`](file:///e:/大模型代码/掌柜智库/app/query_process/agent/nodes/node_rerank.py#L16-L19) 设置了 `MIN_TOPK = 1` 且 `SCORE_DROP_THRESHOLD = 0.10`！只要排第 1 的切片分数比第 2 条高 `0.10`（例如 `0.92` vs `0.81`），`dynamic_top_k()` 在 `cut=1` 就会直接触发 `"相邻分数断崖"` 砍掉后面所有切片，导致只剩 1 个切片进入生成节点！
- **在你项目里的精确改法**：
  1. **用已有 `new.md` 缩小切分并重新入库**（`main_graph.py` 读 `new.md` 不会重复调 MinerU 和 VL 视觉模型，且 `VersionRegistry` 会自动把该商品切换到新切片版本）：
     ```powershell
     .venv\Scripts\python.exe -X utf8 main_graph.py "outputs/<你的文档目录>/document/new.md" --chunk-size 600 --chunk-min-size 120
     ```
     *(验证有效后，将 [`kb/import_process/node_document_split.py`](file:///e:/大模型代码/掌柜智库/kb/import_process/node_document_split.py#L20-L21) 的默认值同步改为 `max_chars: int = 600`、`min_chars: int = 120`)*。
  2. **调高 Rerank 保底切片数与断崖阈值**：修改 [`app/query_process/agent/nodes/node_rerank.py`](file:///e:/大模型代码/掌柜智库/app/query_process/agent/nodes/node_rerank.py#L16-L19)：
     ```python
     MAX_TOPK = 10
     MIN_TOPK = 4               # 原为 1；切片变小(600字)后，至少保底保留 4 片以覆盖完整上下文
     SCORE_DROP_THRESHOLD = 0.20 # 原为 0.10；放宽相邻分数落差容忍度，避免有效补充切片被误砍
     MIN_RELEVANCE_SCORE = 0.10
     ```
  3. **扩大 RRF 融合候选池**：在 `.env` 中把 `RRF_TOP_K=10` 改为 `RRF_TOP_K=20`，让更多小切片进入 Rerank 精选。
  4. **复测对比**：
     ```powershell
     .venv\Scripts\python.exe -X utf8 kb/eval/ragas_eval.py --output-dir outputs/eval/round1_split_rerank
     ```

#### 第二轮优化：解决【提示词表达发散】（前 4 项指标高，但 `answer_correctness` 偏低）
- **症状**：检索出来的 `contexts` 已经完整包含参考答案要点，但生成的回答铺垫多、把多个对象/条件混在一起说，或顺手脑补了常识性的后果（导致 `answer_correctness` 卡在 `0.6x`）。
- **在你项目里的精确改法**：
  - 打开 [`app/query_process/agent/prompts/answer.py`](file:///e:/大模型代码/掌柜智库/app/query_process/agent/prompts/answer.py)，按上文 **【提示词 2】** 合入“不扩写未给原因、问有哪些时列全要点、多对象分组、单题 2～5 句”四条约束（保留 `[1]` `citation_marker` 规则不动）。
  - **复测对比**：
    ```powershell
    .venv\Scripts\python.exe -X utf8 kb/eval/ragas_eval.py --output-dir outputs/eval/round2_prompt
    ```

#### 第三轮优化：解决【噪声干扰与缺失逻辑】（分片召回了，但细节理由张冠李戴）
- **在你项目里的两层处理**：
  1. **线上开联网评测时的噪声隔离**：开启 `--include-web` 测试时，如果百炼 MCP 搜回来的外部通用网页干扰了本地说明书里的严谨警告理由，检查 [`app/query_process/agent/nodes/node_answer_output.py`](file:///e:/大模型代码/掌柜智库/app/query_process/agent/nodes/node_answer_output.py#L32) 的 `LOCAL_PRIMARY_SCORE = 0.70`。若本地切片重排分在 `0.55~0.69` 之间未能触发本地独占过滤，可将 `LOCAL_PRIMARY_SCORE` 适当下调至 `0.55`。
  2. **误触发主体澄清（`answer_status == "needs_clarification"`）**：如果在 `bad_cases.csv` 中看到某题 `contexts` 为空且 `answer_status` 是 `needs_clarification`，说明 `.env` 中 `INTENT_ITEM_MIN_SCORE=0.78` 过高把合法商品名拦住了，微调至 `0.70~0.74` 即可。
  3. **后续实现 [`kb/query_process/node_query_kg.py`](file:///e:/大模型代码/掌柜智库/kb/query_process/node_query_kg.py) 图谱节点时**：直接采用课件 7.3 的防覆盖设计——导入抽图谱时 `Warning` 实体命名强制为 `"警告-<时机/操作>-<核心风险>"` 并把原文完整警告存入 `description`；`node_query_kg` 查询一跳关系时将 `name(description)` 拼入 `RetrievedChunk(source_type="knowledge_graph", content=...)`，即可无缝接入你现有的 `WorkflowState` 证据体系。
