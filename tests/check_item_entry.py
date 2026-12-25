"""主体入口约定：三个必需字段、阶段顺序、任务传播、双向量和 LangGraph 局部合并。"""

from copy import deepcopy
from dataclasses import replace
import importlib
import json
from pathlib import Path
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langgraph.graph import StateGraph, START, END
from kb.import_process.item_services import ItemRecognitionConfig
from nodes import dispatch_task
from state import ImportGraphState, WorkflowState

entry = importlib.import_module("kb.import_process.node_item_name_recognition")
check = TestCase()
passed = []
state = {"task_id": "task-001", "file_title": "设备说明", "chunks": [
    {"chunk_id": "c1", "content": "# 主设备\n\n设备介绍", "extra": {"original": True}},
    {"chunk_id": "c2", "content": "设备安装", "extra": {"original": True}},
]}
before = deepcopy(state)
settings = ItemRecognitionConfig(embedding_backend="bge_m3", embedding_dimension=1024,
                                 bge_model_path="configured-test", milvus_uri="http://milvus.example:19530")
vectors = {"dense": [[1.] + [0.] * 1023], "sparse": [{7: 0.5, 9: 1.}]}

with tempfile.TemporaryDirectory(prefix="item_entry_") as temporary:
    root = Path(temporary)
    settings = replace(settings, bge_model_path=str(root))
    for key in ("chunks", "file_title", "task_id"):
        invalid = {k: v for k, v in state.items() if k != key}
        with patch.object(entry.requests, "Session") as session:
            with check.assertRaises(ValueError):
                entry.node_item_name_recognition(invalid, settings=settings, output_dir=root)
            session.assert_not_called()
    for value in (None, "", " ", "task\nvalue", " padded ", "x" * 129, 123):
        with patch.object(entry.requests, "Session") as session:
            with check.assertRaises(ValueError):
                entry.node_item_name_recognition({**state, "task_id": value}, settings=settings, output_dir=root)
            session.assert_not_called()
    passed.append("三个必需字段与任务编号校验均先于网络调用")

    events = []
    context_builder = entry.build_item_context
    update_builder = entry.build_item_update

    def context_step(*args):
        events.append("context")
        return context_builder(*args)

    def recognize_step(*args):
        events.append("recognize")
        return "主设备", ["设备别名"], "llm", []

    def update_step(*args):
        events.append("update")
        return update_builder(*args)

    def embed_step(texts, config):
        if config.bge_max_length == settings.bge_chunk_max_length:
            events.append("chunk_vectors")
            check.assertIn(texts, [["主设备\n" + chunk["content"]] for chunk in state["chunks"]])
        else:
            events.append("vectors")
            check.assertEqual(texts, ["主设备\n设备别名"])
        return deepcopy(vectors)

    def store_step(record, config, session):
        events.append("store")
        check.assertEqual(record["dense"], vectors["dense"][0])
        check.assertEqual(record["sparse"], vectors["sparse"][0])
        check.assertEqual(record["metadata"]["task_id"], "task-001")
        check.assertEqual(record["metadata"]["chunk_ids"], ["c1", "c2"])
        check.assertEqual(record["source_path"], "")

    with patch.object(entry, "build_item_context", side_effect=context_step), \
         patch.object(entry, "recognize_item_name", side_effect=recognize_step), \
         patch.object(entry, "build_item_update", side_effect=update_step), \
         patch("kb.import_process.bge_embeddings.encode_bge_texts", side_effect=embed_step), \
         patch.object(entry, "upsert_item_record", side_effect=store_step):
        result = entry.node_item_name_recognition(state, settings=settings, output_dir=root)
    check.assertEqual(events, ["context", "recognize", "update", "chunk_vectors", "chunk_vectors", "vectors", "store"])
    check.assertNotIn("chunk_storage_status", result)
    check.assertEqual(result["chunk_embedding_status"], "complete")
    check.assertTrue(all(len(chunk["dense_vector"]) == 1024 and chunk["sparse_vector"] for chunk in result["chunks"]))
    check.assertEqual(result["item_storage_status"], "stored")
    check.assertEqual(result["task_id"], "task-001")
    check.assertTrue(all(chunk["item_name"] == "主设备" and chunk["task_id"] == "task-001" for chunk in result["chunks"]))
    check.assertEqual(state, before)
    backup = json.loads(result["item_result_path"].read_text(encoding="utf-8"))
    check.assertEqual(backup["task_id"], "task-001")
    check.assertEqual(backup["source_path"], "")
    result["chunks"][0]["extra"]["original"] = False
    check.assertEqual(state, before)
    passed.append("仅三个必需字段可执行/步骤顺序/双路向量入库/每片主体与任务回填/备份/输入隔离")

    same = entry.build_item_update(state, "主设备", [], "llm")
    again = entry.build_item_update(state, "主设备", [], "llm")
    other = entry.build_item_update({**state, "task_id": "task-002"}, "主设备", [], "llm")
    check.assertEqual(same["item_document_id"], again["item_document_id"])
    check.assertNotEqual(same["item_document_id"], other["item_document_id"])
    path_state = {**state, "source_path": root / "source.md"}
    path_first = entry.build_item_update(path_state, "主设备", [], "llm")
    path_other = entry.build_item_update({**path_state, "task_id": "task-002"}, "主设备", [], "llm")
    check.assertEqual(path_first["item_document_id"], path_other["item_document_id"])
    passed.append("无路径按task_id幂等/不同任务不串写/有路径保持既有稳定主键")

    check.assertIs(ImportGraphState, WorkflowState)
    graph = StateGraph(ImportGraphState)
    graph.add_node("item", lambda value: entry.node_item_name_recognition(value, settings=ItemRecognitionConfig(), output_dir=root))
    graph.add_edge(START, "item")
    graph.add_edge("item", END)
    with patch.object(entry.requests.Session, "post") as request:
        merged = graph.compile().invoke(state)
    request.assert_not_called()
    check.assertEqual(merged["file_title"], state["file_title"])
    check.assertEqual(merged["task_id"], state["task_id"])
    check.assertEqual(merged["item_name"], state["file_title"])
    check.assertEqual(state, before)
    passed.append("ImportGraphState是同一共享类型/LangGraph合并保留输入字段/缺配置不伪报成功")

    path = root / "source.md"
    path.write_text("# 设备", encoding="utf-8")
    original = {"source_path": path, "task_id": "caller-task"}
    check.assertEqual(dispatch_task(original)["task_id"], "caller-task")
    check.assertEqual(original, {"source_path": path, "task_id": "caller-task"})
    first = dispatch_task({"source_path": path})
    second = dispatch_task({"source_path": path})
    check.assertNotEqual(first["task_id"], second["task_id"])
    with check.assertRaises(ValueError):
        dispatch_task({"source_path": path, "task_id": ""})
    passed.append("完整工作流分发自动生成任务编号/保留调用方编号/显式无效编号不覆盖")

for name in passed:
    print("PASS:", name)
print(f"PASS: {len(passed)} groups")
