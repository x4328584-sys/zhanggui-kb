"""兼容旧节点路径，主图与新目录使用同一个真实实现。"""

from app.query_process.agent.nodes.node_search_embedding import node_search_embedding

__all__ = ["node_search_embedding"]
