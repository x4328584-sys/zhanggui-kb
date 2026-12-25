"""显式运行才访问百炼：验证实际联网搜索、共享状态合并和安全日志。"""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from langgraph.graph import END, START, StateGraph
from app.query_process.agent.nodes.node_web_search_mcp import node_web_search_mcp
from state import WorkflowState
from workflow_logging import configure_logging


async def main():
    out = ROOT / "outputs" / "web_search_mcp_live"
    log_path = configure_logging(out)
    initial = {"rewritten_query": "阿里云百炼 MCP 联网搜索官方文档", "item_names": [],
               "retrieval_results": {"question_vector": {"query": "独立分支", "chunks": [], "status": "complete"}}}
    before = deepcopy(initial)
    builder = StateGraph(WorkflowState)
    builder.add_node("node_web_search_mcp", node_web_search_mcp)
    builder.add_edge(START, "node_web_search_mcp")
    builder.add_edge("node_web_search_mcp", END)
    result = await builder.compile().ainvoke(initial)
    assert initial == before
    assert result["retrieval_results"]["question_vector"] == initial["retrieval_results"]["question_vector"]
    branch = result["retrieval_results"]["web_search"]
    docs = result["web_search_docs"]
    assert branch["status"] == "complete" and 1 <= len(docs) <= 5
    assert len(docs) == len(result["web_chunks"]) == len(branch["chunks"])
    for doc in docs:
        assert set(doc) == {"title", "url", "snippet"}
        assert all(isinstance(value, str) and value and value == value.strip() for value in doc.values())
    report = {"status": "passed", "protocol": "Streamable HTTP", "tool": "search_pro",
              "documents": len(docs), "elapsed_seconds": round(branch["elapsed_seconds"], 3),
              "input_unchanged": True, "other_branches_preserved": True,
              "log_file": str(log_path.relative_to(ROOT))}
    (out / "result.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
