"""LangGraph：分发 → Markdown/PDF → 可选图片处理 → 可选文档切分。"""

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

if TYPE_CHECKING:
    from image_processing import ImageConfig
    from kb.import_process.node_document_split import SplitConfig
    from kb.import_process.item_services import ItemRecognitionConfig

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

import nodes
from state import WorkflowState
from workflow_logging import logger, log_step


def route_document(state: WorkflowState) -> Literal["pdf", "markdown"]:
    """根据分发节点写入的文件类型选择条件边。"""
    file_type = state.get("file_type")
    if file_type not in {"pdf", "markdown"}:
        raise ValueError("分发节点未产生有效的 file_type，无法选择后续节点")
    logger.info("[route_document] 条件分支=%s", file_type)
    return file_type


@log_step
def _import_recognized(state: WorkflowState, *, settings, output_dir, image_config) -> dict:
    """主图识别结果必须在切片候选写入及版本回收前完整通过。"""
    from kb.import_process.bge_embeddings import serialize_bge_vectors
    from kb.import_process.node_import_milvus import node_import_milvus

    if (state.get("item_recognition_source") != "llm" or state.get("item_storage_status") != "stored"
            or state.get("item_missing_settings") or state.get("image_warnings")):
        raise ValueError("主体或图像处理未完成")
    serialize_bge_vectors({"dense_vecs": [state.get("item_dense_vector")],
                           "lexical_weights": [state.get("item_sparse_vector")]}, 1)
    stats = state.get("chunk_embedding_stats") or {}
    count = len(state.get("chunks") or [])
    if (not count or state.get("split_stats", {}).get("total_chunks") != count
            or state.get("chunk_embedding_status") != "complete" or stats.get("total") != count
            or stats.get("succeeded") != count or stats.get("failed") != 0):
        raise ValueError("切分和向量统计未完整通过")
    logger.info("[node_import_milvus] 主体与向量统计通过 | 切片=%d", count)
    update = node_import_milvus(state, settings=settings, output_dir=output_dir)
    if image_config is not None and state.get("image_results"):
        from kb.import_process.image_retention import after_image_publication
        after_image_publication(state, update, settings, image_config)
    return update


def build_workflow(
    output_dir: str | Path = "outputs",
    *,
    mineru_executable: str = "mineru-kit",
    timeout_seconds: float = 1800,
    tier: Literal["basic", "standard"] = "basic",
    api_url: str | None = None,
    api_key: str = "",
    image_config: "ImageConfig | None" = None,
    split_config: "SplitConfig | None" = None,
    item_config: "ItemRecognitionConfig | None" = None,
) -> CompiledStateGraph:
    """注册节点与边，并编译为可 invoke/stream 的 LangGraph。"""
    if item_config is not None and split_config is None:
        raise ValueError("主体识别必须接在文档切分后，请提供 split_config")
    builder = StateGraph(WorkflowState)
    builder.add_node("dispatch_task", nodes.dispatch_task, input_schema=WorkflowState)
    builder.add_node("read_markdown", nodes.read_markdown, input_schema=WorkflowState)
    builder.add_node(
        "parse_pdf",
        partial(
            nodes.parse_pdf,
            output_dir=output_dir,
            mineru_executable=mineru_executable,
            timeout_seconds=timeout_seconds,
            tier=tier,
            api_url=api_url,
            api_key=api_key,
        ),
        input_schema=WorkflowState,
    )
    builder.add_edge(START, "dispatch_task")
    builder.add_conditional_edges(
        "dispatch_task", route_document,
        {"pdf": "parse_pdf", "markdown": "read_markdown"},
    )
    tail = END
    if item_config is not None:
        from kb.import_process.node_item_name_recognition import node_item_name_recognition

        builder.add_node("node_item_name_recognition", partial(node_item_name_recognition, settings=item_config,
                                                              output_dir=output_dir), input_schema=WorkflowState)
        builder.add_node("node_import_milvus", partial(_import_recognized, settings=item_config, image_config=image_config,
                                                      output_dir=output_dir), input_schema=WorkflowState)
        builder.add_edge("node_item_name_recognition", "node_import_milvus")
        builder.add_edge("node_import_milvus", END)
        tail = "node_item_name_recognition"
    if split_config is not None:
        from kb.import_process.node_document_split import node_document_split

        builder.add_node("node_document_split", partial(node_document_split, settings=split_config,
                                                        output_dir=output_dir), input_schema=WorkflowState)
        builder.add_edge("node_document_split", tail)
        tail = "node_document_split"
    if image_config is not None:
        from image_processing import get_shared_image_limiter
        from kb.import_process.node_md_img import node_md_img

        builder.add_node(
            "process_images",
            partial(node_md_img, settings=image_config, version_managed=item_config is not None,
                    limiter=get_shared_image_limiter(image_config)),
            input_schema=WorkflowState,
        )
        builder.add_edge("read_markdown", "process_images")
        builder.add_edge("parse_pdf", "process_images")
        builder.add_edge("process_images", tail)
    else:
        builder.add_edge("read_markdown", tail)
        builder.add_edge("parse_pdf", tail)
    graph = builder.compile()
    logger.info("[build_workflow] 编译完成 | 图片节点=%s | 切分节点=%s | 主体识别=%s",
                image_config is not None, split_config is not None, item_config is not None)
    return graph


@log_step
def run_initial_nodes(
    state: WorkflowState,
    output_dir: str | Path = "outputs",
    *,
    mineru_executable: str = "mineru-kit",
    timeout_seconds: float = 1800,
    tier: Literal["basic", "standard"] = "basic",
    api_url: str | None = None,
    api_key: str = "",
    image_config: "ImageConfig | None" = None,
    split_config: "SplitConfig | None" = None,
    item_config: "ItemRecognitionConfig | None" = None,
) -> WorkflowState:
    """编译并执行 LangGraph，返回合并后的最终状态。"""
    graph = build_workflow(
        output_dir,
        mineru_executable=mineru_executable,
        timeout_seconds=timeout_seconds,
        tier=tier,
        api_url=api_url,
        api_key=api_key,
        image_config=image_config,
        split_config=split_config,
        item_config=item_config,
    )
    return cast(WorkflowState, graph.invoke(state))
