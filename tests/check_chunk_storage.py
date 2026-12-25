"""离线切片入库验证：失败隔离、幂等、结构兼容和日志脱敏。"""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.import_process.chunk_storage import (
    build_chunk_record, chunk_collection_schema, ensure_chunk_collection, store_document_chunks)
from kb.import_process.item_services import ItemRecognitionConfig, load_item_config

check = TestCase()
settings = ItemRecognitionConfig(embedding_backend="bge_m3", embedding_dimension=1024,
                                 embedding_model="BAAI/bge-m3", milvus_uri="http://test.invalid:19530",
                                 milvus_chunk_batch_size=2)
state = {"item_document_id": "d"*64, "item_id": "a"*64, "item_name": '网关"测试\\',
         "task_id": "test-001", "file_title": "设备说明", "source_path": "a.md",
         "chunk_embedding_status": "complete", "chunk_embedding_failed_ids": []}
state["chunks"] = [{**{k: state[k] for k in ("item_document_id", "item_id", "item_name", "task_id")},
                    "chunk_id": f"c{i}", "content": f"中文正文 {i} \"引号\"\\路径", "index": i,
                    "custom": {"original": True}, "dense_vector": [1.] + [0.]*1023,
                    "sparse_vector": {"7": 0.5}} for i in range(5)]
before = deepcopy(state)
passed = []


def fake_client():
    schema, _ = chunk_collection_schema(settings)
    client = Mock()
    client.has_collection.return_value = True
    client.describe_collection.return_value = schema.to_dict()
    client.list_indexes.return_value = ["chunk_dense", "chunk_sparse"]
    client.describe_index.side_effect = lambda name, index, **kw: {
        "field_name": "dense" if index == "chunk_dense" else "sparse", "metric_type": "IP",
        "index_type": "AUTOINDEX" if index == "chunk_dense" else "SPARSE_INVERTED_INDEX"}
    client.upsert.side_effect = lambda name, data, **kw: {"upsert_count": len(data), "ids": [r["id"] for r in data]}
    return client


record = build_chunk_record(state["chunks"][0], state)
check.assertEqual(record["content"], state["chunks"][0]["content"])
check.assertEqual(record["sparse"], {7: 0.5})
check.assertEqual(record["id"], build_chunk_record(state["chunks"][0], state)["id"])
other = deepcopy(state)
other["item_document_id"] = other["chunks"][0]["item_document_id"] = "e"*64
check.assertNotEqual(record["id"], build_chunk_record(other["chunks"][0], other)["id"])
record["metadata"]["custom"]["original"] = False
check.assertEqual(state, before)
passed.append("稳定主键/不同文档隔离/原文与JSON稀疏键转换/深复制")

client = fake_client()
result = store_document_chunks(state, settings, client=client)
check.assertEqual(result["chunk_storage_stats"], {"total": 5, "stored": 5, "failed": 0, "skipped": 0, "batches": 3, "failed_batches": 0})
check.assertEqual(result["chunk_storage_status"], "stored")
check.assertEqual([len(c.kwargs["data"]) for c in client.upsert.call_args_list], [2,2,1])
check.assertEqual(state, before)
first_ids = result["chunk_storage_record_ids"]
check.assertEqual(first_ids, store_document_chunks(state, settings, client=client)["chunk_storage_record_ids"])
passed.append("逐片记录2+2+1分批/确认回执/重试主键不变/输入隔离")

for mode in ("raise", "receipt"):
    client = fake_client()
    def upsert(name, data, **kw):
        if data[0]["chunk_id"] == "c2":
            if mode == "raise":
                raise RuntimeError("PRIVATE-BODY-KEY")
            return {"upsert_count": len(data), "ids": []}
        return {"upsert_count": len(data), "ids": [r["id"] for r in data]}
    client.upsert.side_effect = upsert
    with check.assertLogs("zhanggui", "DEBUG") as captured:
        result = store_document_chunks(state, settings, client=client)
    check.assertEqual(result["chunk_storage_failed_ids"], ["c2", "c3"])
    check.assertEqual(result["chunk_storage_stats"]["stored"], 3)
    check.assertEqual(result["chunk_storage_status"], "partial")
    check.assertNotIn("PRIVATE-BODY-KEY", " ".join(captured.output))
    check.assertNotIn(state["chunks"][0]["content"], " ".join(captured.output))
passed.append("中间批异常与错误回执均继续/未确认不计成功/日志脱敏")

partial = deepcopy(state)
partial.update(chunk_embedding_status="partial", chunk_embedding_failed_ids=["c1"])
partial["chunks"][2]["content"] = "中" * 22000
result = store_document_chunks(partial, settings, client=fake_client())
check.assertEqual(result["chunk_storage_skipped_ids"], ["c1"])
check.assertEqual(result["chunk_storage_failed_ids"], ["c2"])
check.assertEqual(result["chunk_storage_stats"]["stored"], 3)
passed.append("向量失败片即使含旧向量也跳过/单片超容量隔离")

client = fake_client()
store_document_chunks(state, replace(settings, milvus_uri=""), client=client)
check.assertEqual(client.mock_calls, [])
result = store_document_chunks({**state, "chunk_embedding_status": "failed"}, settings, client=client)
check.assertEqual(result["chunk_storage_status"], "skipped")
check.assertEqual(client.mock_calls, [])
for status, ids in (("complete", ["c0"]), ("partial", []), ("partial", ["unknown"])):
    with check.assertRaises(ValueError):
        store_document_chunks({**state, "chunk_embedding_status": status, "chunk_embedding_failed_ids": ids}, settings, client=client)
passed.append("缺配置/无本次向量不联网/错误向量状态拒绝")

client = fake_client()
client.has_collection.return_value = False
ensure_chunk_collection(client, settings)
client.create_collection.assert_called_once()
client = fake_client()
client.has_collection.side_effect = [False, True]
client.create_collection.side_effect = RuntimeError("lost receipt")
ensure_chunk_collection(client, settings)
for mode in ("fingerprint", "dimension", "index"):
    client = fake_client()
    if mode == "fingerprint":
        client.describe_collection.return_value["description"] = "foreign"
    elif mode == "dimension":
        client.describe_collection.return_value["fields"][-2]["params"]["dim"] = 8
    else:
        client.describe_index.side_effect = None
        client.describe_index.return_value = {"field_name": "dense", "index_type": "AUTOINDEX", "metric_type": "COSINE"}
    result = store_document_chunks(state, settings, client=client)
    check.assertEqual(result["chunk_storage_status"], "failed")
    check.assertEqual(result["chunk_storage_stats"]["failed"], 5)
    client.upsert.assert_not_called()
    client.drop_collection.assert_not_called()
passed.append("集合创建/并发创建兜底/不兼容集合拒绝且不覆盖")

for bad in (0, 129, True):
    with check.assertRaises(ValueError):
        replace(settings, milvus_chunk_batch_size=bad)
with check.assertRaises(ValueError):
    replace(settings, milvus_chunk_collection=settings.milvus_collection)
loaded = load_item_config({"MILVUS_CHUNK_COLLECTION": "chunks_test", "MILVUS_CHUNK_BATCH_SIZE": "3"})
check.assertEqual((loaded.milvus_chunk_collection, loaded.milvus_chunk_batch_size), ("chunks_test", 3))
passed.append("切片集合与批大小配置校验")

for name in passed:
    print("PASS:", name)
print(f"PASS: {len(passed)} groups")
