"""LangGraph 的共享状态结构；后续节点需要的字段再按需添加。"""

from pathlib import Path
from copy import deepcopy
from operator import add
from typing import Annotated, Literal, NotRequired, TypedDict
import unicodedata

from workflow_logging import logger, log_step


class ImageResult(TypedDict):
    """单张去重图片的摘要及存储结果，不含凭据。"""

    sha256: str
    summary: str
    object_name: str
    url: str


class HeadingInfo(TypedDict):
    level: int
    title: str


class DocumentChunk(TypedDict):
    # 源编号始终为字符串；数据库自增主键独立存入 pk，不改变源编号类型。
    chunk_id: str
    pk: NotRequired[int]
    source_chunk_id: NotRequired[str]
    import_version: NotRequired[str]
    index: int
    content: str
    file_title: str
    parent_title: str
    section_title: str
    heading_path: list[HeadingInfo]
    source_path: str
    section_index: int
    start_char: int
    end_char: int
    start_line: int
    end_line: int
    char_count: int
    oversized: bool
    item_name: NotRequired[str]
    item_id: NotRequired[str]
    item_aliases: NotRequired[list[str]]
    item_document_id: NotRequired[str]
    task_id: NotRequired[str]
    dense_vector: NotRequired[list[float]]
    sparse_vector: NotRequired[dict[int, float]]


class ChunkEmbeddingStats(TypedDict):
    total: int
    succeeded: int
    failed: int
    batch_size: int
    batches: int
    failed_batches: int
    max_tokens: int


class ItemSparseInfo(TypedDict):
    method: Literal["milvus_bm25", "bge_m3"]
    field: Literal["sparse"]
    generated: bool


class ChunkStorageStats(TypedDict):
    total: int
    stored: int
    failed: int
    skipped: int
    batches: int
    failed_batches: int


class SplitStats(TypedDict):
    total_chunks: int
    heading_sections: int
    total_chars: int
    min_chars: int
    max_chars: int
    average_chars: float
    oversized_chunks: int
    short_chunks: int


class ChatMessage(TypedDict):
    """单条历史消息；按时间顺序保存，正文不进入日志。"""

    role: Literal["system", "user", "assistant"]
    content: str
    item_names: NotRequired[list[str]]  # P32 当前会话最新有效推荐，供序号复核。


class RetrievedChunk(TypedDict):
    """统一证据结构：数据库切片、网页片段和图谱事实均可参与排序。"""

    evidence_id: str
    source_type: Literal["milvus", "web", "knowledge_graph"]
    file_title: str
    content: str
    pk: NotRequired[int]
    item_name: NotRequired[str]
    chunk_id: NotRequired[str | int]  # 查询结果的融合标识；不改变导入流程的源切片编号。
    collection_name: NotRequired[str]
    source_chunk_id: NotRequired[str]
    parent_title: NotRequired[str]
    import_version: NotRequired[str]
    score: NotRequired[float]
    score_type: NotRequired[str]
    source_url: NotRequired[str]
    graph_entity_ids: NotRequired[list[str]]
    retrieval_directions: NotRequired[list[str]]
    source_ranks: NotRequired[dict[str, int]]
    source_scores: NotRequired[dict[str, float]]
    rrf_score: NotRequired[float]
    rerank_score: NotRequired[float]
    metadata: NotRequired[dict[str, object]]


class WebSearchDocument(TypedDict):
    """联网搜索节点面向后续业务的三个核心字段。"""

    title: str
    url: str
    snippet: str


class RerankedDocument(TypedDict):
    """Rerank 的标准输出；原检索分数与新的相关性分数分别存储。"""

    text: str
    title: str
    doc_id: str | int | None
    chunk_id: str | int | None
    url: str
    source: Literal["local", "web"]
    score: float
    rerank_score: float
    evidence_id: str
    content: str
    file_title: str
    source_type: Literal["milvus", "web"]
    retrieval_score: NotRequired[float]
    rrf_score: NotRequired[float]
    source_ranks: NotRequired[dict[str, int]]
    source_scores: NotRequired[dict[str, float]]
    metadata: NotRequired[dict[str, object]]


RetrievalDirection = Literal["question_vector", "hyde_vector", "web_search", "knowledge_graph"]


class EntityReference(TypedDict):
    """主体候选或已确认主体，不覆盖导入流程的 item_name。"""

    entity_id: str
    name: str
    source: Literal["history", "llm", "milvus", "knowledge_graph", "user"]
    aliases: NotRequired[list[str]]
    score: NotRequired[float]
    query_name: NotRequired[str]
    match_method: NotRequired[str]
    score_type: NotRequired[str]


class PendingIntent(TypedDict):
    """一个等待补充的问题；不保存答案或检索结果。"""

    question: str
    item_names: list[str]
    confirmed_entities: list[EntityReference]
    candidates: list[EntityReference]
    pending_type: NotRequired[Literal["product"]]
    requested_slot: Literal["question", "item_names"]
    clarification_round: int


class PendingMemory(TypedDict):
    pending_type: Literal["memory"]
    operation: Literal["forget", "correct"]
    ids: list[str]
    replacement: str
    expires: int


class DialogueState(TypedDict):
    """随已完成助手回合原子保存的轻量意图上下文。"""

    version: int
    revision: int
    last_task_id: str
    last_intent: str
    confirmed_entities: list[EntityReference]
    pending: PendingIntent | PendingMemory | None


class RetrievalPlan(TypedDict):
    """单次请求的检索计划；具体默认值及运行时校验由后续入口提供。"""

    enabled_directions: list[RetrievalDirection]
    branch_top_k: int
    rrf_k: int
    rrf_weights: NotRequired[dict[str, float]]
    rrf_top_k: int
    rerank_max_top_k: int  # 旧计划占位；node_rerank统一读取全局MAX_TOPK，硬上限10。
    max_clarification_rounds: int
    context_max_chars: int
    rerank_min_score: NotRequired[float]
    rerank_score_drop: NotRequired[float]


class QueryPlanStep(TypedDict):
    """有界子查询；商品范围只能取已确认范围的非空子集。"""

    id: str
    query: str
    item_names: list[str]
    depends_on: list[str]
    use_hyde: bool
    use_web: bool


class QueryPlan(TypedDict):
    """最多三个子查询，依赖只能指向前序步骤，深度最多两层。"""

    mode: Literal["single", "parallel", "sequential"]
    subqueries: list[QueryPlanStep]


class SubqueryResult(TypedDict):
    """检索执行器按子问题单独保存真实证据；不含假设答案。"""

    id: str
    query: str
    item_names: list[str]
    status: Literal["complete", "failed", "blocked"]
    docs: list[dict[str, object]]
    depends_on: list[str]
    dependency_evidence_ids: list[str]
    # 已验证的原文摘录仅用于答案裁剪后的引用核验，不进入公开响应。
    dependency_quotes: NotRequired[list[dict[str, str]]]
    error_code: NotRequired[str]


class AnswerCitation(TypedDict):
    """回答引用仅指向实际选入上下文的 evidence_id。"""

    evidence_id: str
    file_title: str
    source_type: Literal["milvus", "web", "knowledge_graph"]
    source_url: NotRequired[str]


class RetrievalBranchResult(TypedDict):
    """一条检索方向的查询及结果；失败与正常零命中分别表达。"""

    query: str
    chunks: list[RetrievedChunk]
    status: Literal["complete", "failed", "skipped"]
    elapsed_seconds: NotRequired[float]
    error_code: NotRequired[str]


@log_step
def merge_retrieval_results(
    current: dict[str, RetrievalBranchResult],
    update: dict[str, RetrievalBranchResult],
) -> dict[str, RetrievalBranchResult]:
    """按方向合并局部结果；不同方向保留，同方向重试替换，不修改输入。"""
    for value in (current, update):
        if not isinstance(value, dict):
            raise ValueError("检索分支结果必须为字典")
        for direction, result in value.items():
            if not isinstance(direction, str) or not direction.strip() or direction != direction.strip():
                raise ValueError("检索方向必须为非空且无首尾空白的字符串")
            if (not isinstance(result, dict) or not isinstance(result.get("query"), str)
                    or not result["query"].strip() or not isinstance(result.get("chunks"), list)
                    or not isinstance(result.get("status"), str)
                    or result["status"] not in {"complete", "failed", "skipped"}
                    or any(not isinstance(chunk, dict) for chunk in result["chunks"])):
                raise ValueError("检索分支需包含有效 query、chunks 和 status")
            if result["status"] != "complete" and result["chunks"]:
                raise ValueError("失败或跳过的检索分支不得保留命中切片")
    merged = deepcopy(current)
    merged.update(deepcopy(update))
    logger.debug("[merge_retrieval_results] 合并完成 | 更新方向=%d | 总方向=%d | 命中总数=%d",
                 len(update), len(merged), sum(len(result["chunks"]) for result in merged.values()))
    return merged


class WorkflowState(TypedDict, total=False):
    """节点读取状态快照，返回字段更新，由 StateGraph 合并。"""

    # 阶段约束由入口校验：分发要求 source_path，主体节点要求 task_id/chunks/file_title。
    source_path: str | Path
    task_id: str
    file_type: Literal["pdf", "markdown"]
    markdown: str
    markdown_path: Path
    asset_base_dir: Path
    original_markdown_path: Path
    image_results: list[ImageResult]
    image_manifest_path: Path
    image_warnings: list[str]
    file_title: str
    chunks: list[DocumentChunk]
    chunk_json_path: Path
    split_stats: SplitStats
    split_warnings: list[str]
    item_name: str
    item_aliases: list[str]
    item_id: str
    item_document_id: str
    item_recognition_source: Literal["llm", "fallback"]
    item_dense_vector: list[float] | None
    item_sparse_vector: dict[int, float] | None
    item_sparse: ItemSparseInfo
    item_storage_status: Literal["pending_config", "failed", "stored"]
    item_missing_settings: list[str]
    item_warnings: list[str]
    item_result_path: Path
    chunk_embedding_status: Literal["complete", "partial", "failed", "pending_config", "unsupported"]
    chunk_embedding_stats: ChunkEmbeddingStats
    chunk_embedding_failed_ids: list[str]
    chunk_storage_status: Literal["pending_config", "skipped", "partial", "failed", "stored"]
    chunk_storage_collection: str
    chunk_storage_stats: ChunkStorageStats
    chunk_storage_failed_ids: list[str]
    chunk_storage_skipped_ids: list[str]
    chunk_storage_record_ids: list[str | int]
    chunk_vector_dimension: int
    milvus_import_status: Literal["complete", "partial", "failed", "skipped", "pending_config"]
    milvus_import_warnings: list[str]
    milvus_import_result_path: Path
    milvus_import_version: str
    milvus_version_db_path: str
    chunk_cleanup_status: Literal["complete", "failed", "skipped", "deferred"]
    chunk_cleanup_stats: dict[str, int | None]

    # 检索流程：每次问题使用独立状态实例，所有节点读取快照并返回局部更新。
    # 原问题不被改写覆盖；历史按时间排序，由入口或会话管理节点单独写入。
    session_id: str
    is_stream: bool
    # 查询骨架的执行标记与节点轨迹；轨迹只含节点名，不含业务正文。
    query_execution_mode: Literal["stub", "live"]
    query_node_trace: Annotated[list[str], add]
    original_question: str
    rewritten_question: str
    # 查询向量节点的新命名输入；兼容上面的既有主图字段。
    original_query: str
    rewritten_query: str
    item_names: list[str]
    embedding_chunks: list[RetrievedChunk]
    web_chunks: list[RetrievedChunk]  # MCP 返回的真实网页标题、链接、摘要，不代表可信指令。
    web_search_docs: list[WebSearchDocument]
    chat_history: list[ChatMessage]
    dialogue_state: DialogueState
    memory_scope: str
    memory_context: list[dict]
    memory_control: bool
    memory_extract: bool
    memory_comparison: bool
    dialogue_summary: dict[str, str | int]
    # 确认节点是否已将本轮用户消息同步到MongoDB；不代表助手回答已保存。
    history_user_saved: bool
    history_assistant_saved: bool  # Web运行交最终容量预检后存档。
    intent_status: Literal["pending", "clear", "needs_clarification"]
    intent_summary: str
    clarification_question: str
    clarification_round: int
    entity_candidates: list[EntityReference]
    confirmed_entities: list[EntityReference]
    retrieval_plan: RetrievalPlan
    # 查询规划与既有“检索方向计划”分开；由规划/执行节点依次单写，无并行 reducer。
    query_plan: QueryPlan
    subquery_results: dict[str, SubqueryResult]
    # supported 只代表筛选后存在可供检索支持的证据，不等同事实全面核验。
    evidence_coverage: dict[str, Literal["supported", "missing", "failed", "blocked"]]
    query_round: int
    # HyDE 只用来构造检索查询，不能直接作为回答的事实证据。
    hypothetical_answer: str
    hyde_chunks: list[RetrievedChunk]  # 仅保存实际召回证据，不把假设文档当证据。
    hyde_embedding_chunks: list[RetrievedChunk]  # HyDE 召回的业务命名，与 hyde_chunks 同值独立复制。
    query_dense_vector: list[float]
    query_sparse_vector: dict[int, float]
    hyde_dense_vector: list[float]
    hyde_sparse_vector: dict[int, float]
    # 每个并行分支只写自己的方向键；同方向顺序重试会替换该路结果。
    retrieval_results: Annotated[dict[str, RetrievalBranchResult], merge_retrieval_results]
    retrieved_chunks: list[RetrievedChunk]  # RRF 融合去重后的候选，图示 Top 10。
    rrf_chunks: list[dict[str, object]]  # RRF业务输出，兼容只有chunk_id的独立算法输入。
    reranked_docs: list[RerankedDocument]   # 标准文档，score为重排分；Web的doc_id/chunk_id为None。
    reranked_chunks: list[RetrievedChunk]   # 兼容证据，保留原score，新增rerank_score。
    context_chunks: list[RetrievedChunk]    # 上下文预算内实际提供给回答节点的证据。
    retrieval_status: Literal["pending", "needs_clarification", "running", "complete", "partial", "failed", "stub_complete"]
    retrieval_warnings: list[str]
    answer: str
    image_urls: list[str]  # 实际上下文提取的图片或前置回答显式附图。
    answer_citations: list[AnswerCitation]
    answer_status: Literal["pending", "needs_clarification", "generated", "insufficient_evidence", "failed", "stub"]


# 同一个共享状态类型的兼容名称，不另建一套状态结构。
ImportGraphState = WorkflowState
RetrievalGraphState = WorkflowState


def validate_task_id(task_id: str) -> str:
    """校验原始任务标识，不生成、不修剪，也不把它用作文件路径。"""
    if (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128
            or task_id != task_id.strip()
            or any(unicodedata.category(char).startswith("C") for char in task_id)):
        raise ValueError("task_id 必须为不带首尾空白和控制字符的 1 至 128 字符文本")
    return task_id
