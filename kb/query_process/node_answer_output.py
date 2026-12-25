"""兼容既有注册路径，实际答案节点位于 app.query_process.agent.nodes。"""
from app.query_process.agent.nodes.node_answer_output import (
    node_answer_output, select_answer_documents, build_answer_prompt,
    build_answer_citations, _extract_images_from_docs,
)

__all__ = ["node_answer_output", "select_answer_documents", "build_answer_prompt",
           "build_answer_citations", "_extract_images_from_docs"]
