"""BGE 适配边界与节点回归：不下载模型，不调用外部服务。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import json
import math
from pathlib import Path
import sys
import tempfile
from threading import Barrier
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.import_process.bge_embeddings import (
    _load_bge_model_cached, encode_bge_text, encode_bge_texts, load_bge_model, serialize_bge_vectors,
)
from kb.import_process.item_services import ItemRecognitionConfig, ensure_item_collection, item_collection_schema
from kb.import_process.node_item_name_recognition import node_item_name_recognition

check = TestCase()
passed = []
settings = ItemRecognitionConfig(embedding_backend="bge_m3", embedding_dimension=1024, bge_batch_size=2)
dense = np.zeros((2, 1024), dtype=np.float32)
dense[0, 0] = 0.9999
dense[1, 1] = 1
raw = {"dense_vecs": dense, "lexical_weights": [{np.int64(7): np.float32(3), "8": np.float32(4)}, {"9": np.float32(2)}]}
vectors = serialize_bge_vectors(raw, 2)
check.assertTrue(all(type(value) is float for row in vectors["dense"] for value in row))
check.assertTrue(all(type(key) is int and type(value) is float for row in vectors["sparse"] for key, value in row.items()))
check.assertEqual(vectors["sparse"][0], {7: 3.0, 8: 4.0})
check.assertEqual(math.sqrt(sum(v * v for v in vectors["sparse"][0].values())), 5)
check.assertEqual(vectors["dense"][0][0], 1.0)
json.dumps(vectors, allow_nan=False)
passed.append("NumPy类型转原生/JSON可序列化/Dense单位化/Sparse保留原始权重")

for bad_sparse in ({}, {True: 1}, {np.bool_(True): 1}, {np.float64(2.0): 1}, {"2.0": 1},
                   {-1: 1}, {2**32 - 1: 1}, {1: float("nan")}, {1: float("inf")},
                   {1: -1}, {1: 0}, {1: True}, {1: "2"}, {1: 1, "1": 2}, {"١": 2}):
    with check.assertRaises(RuntimeError):
        serialize_bge_vectors({"dense_vecs": dense[:1], "lexical_weights": [bad_sparse]}, 1)
for bad_dense in (np.zeros((1, 1024)), np.ones((1, 1024)), np.ones((1, 5)),
                  np.full((1, 1024), np.nan), np.full((1, 1024), np.inf),
                  np.ones((1, 1024), dtype=bool), np.full((1, 1024), "x")):
    with check.assertRaises(RuntimeError):
        serialize_bge_vectors({"dense_vecs": bad_dense, "lexical_weights": [{1: 1}]}, 1)
with check.assertRaises(RuntimeError):
    serialize_bge_vectors(raw, 1)
passed.append("非法索引/重复索引/非法权重/维度/行数/非单位向量均拒绝")

with patch("kb.import_process.bge_embeddings.load_bge_model") as loader:
    for bad in ([], "text", None, ("text",), [""], [" \t"], [1], ["ok", None]):
        with check.assertRaises(ValueError):
            encode_bge_texts(bad, settings)
    loader.assert_not_called()
passed.append("空列表/非列表/空白项/错误类型在加载模型前失败")

model = MagicMock()
model.tokenizer.return_value = {"input_ids": [1, 2]}
last = {"dense_vecs": dense[:1], "lexical_weights": [{"10": np.float32(2)}]}
model.encode.side_effect = [raw, last]
inputs = ["第一条", "第二条", "第三条"]
before = list(inputs)
with patch("kb.import_process.bge_embeddings.load_bge_model", return_value=model):
    result = encode_bge_texts(inputs, settings)
check.assertEqual(inputs, before)
check.assertEqual([call.args[0] for call in model.encode.call_args_list], [inputs[:2], inputs[2:]])
check.assertEqual(result["sparse"], [{7: 3.0, 8: 4.0}, {9: 2.0}, {10: 2.0}])
for call in model.encode.call_args_list:
    check.assertTrue(call.kwargs["return_dense"])
    check.assertTrue(call.kwargs["return_sparse"])
    check.assertFalse(call.kwargs["return_colbert_vecs"])
model.encode.reset_mock(side_effect=True)
model.encode.return_value = last
with patch("kb.import_process.bge_embeddings.load_bge_model", return_value=model):
    d, s = encode_bge_text("text", settings)
check.assertEqual((d, s), (result["dense"][2], result["sparse"][2]))
passed.append("批次大小/输入顺序/三条结果/原列表不变/单条兼容入口")

model.encode.reset_mock()
model.tokenizer.side_effect = [{"input_ids": [1]}, {"input_ids": [1] * 513}]
with patch("kb.import_process.bge_embeddings.load_bge_model", return_value=model):
    with check.assertRaises(ValueError):
        encode_bge_texts(["ok", "too long"], settings)
model.encode.assert_not_called()
model.tokenizer.side_effect = None
model.encode.side_effect = [raw, RuntimeError("PRIVATE-CONTENT")]
with patch("kb.import_process.bge_embeddings.load_bge_model", return_value=model), check.assertLogs("zhanggui", "DEBUG") as logs:
    with check.assertRaises(RuntimeError):
        encode_bge_texts(inputs, settings)
check.assertIn("ERROR", " ".join(logs.output))
check.assertNotIn("PRIVATE-CONTENT", " ".join(logs.output))
check.assertNotIn(inputs[0], " ".join(logs.output))
passed.append("任意项超长不推理/中途异常不返回部分结果/日志不泄露原文或异常正文")

with tempfile.TemporaryDirectory(prefix="bge_adapter_") as temporary:
    root = Path(temporary)
    for filename in ("config.json", "tokenizer.json", "tokenizer_config.json", "pytorch_model.bin", "sparse_linear.pt", "colbert_linear.pt"):
        (root / filename).write_bytes(b"test")
    _load_bge_model_cached.cache_clear()
    fake_model = object()
    constructor = MagicMock(side_effect=lambda *args, **kwargs: (time.sleep(0.03), fake_model)[1])
    barrier = Barrier(8)
    with patch.dict(sys.modules, {"FlagEmbedding": SimpleNamespace(BGEM3FlagModel=constructor), "torch": SimpleNamespace()}):
        with ThreadPoolExecutor(max_workers=8) as pool:
            models = list(pool.map(lambda _: (barrier.wait(), load_bge_model(str(root), "cpu", False))[1], range(8)))
        check.assertTrue(all(value is fake_model for value in models))
        constructor.assert_called_once()
        check.assertTrue(constructor.call_args.kwargs["normalize_embeddings"])
        check.assertTrue(constructor.call_args.kwargs["local_files_only"])
        check.assertFalse(constructor.call_args.kwargs["trust_remote_code"])
        check.assertEqual(load_bge_model.cache_info().hits, 7)
        _load_bge_model_cached.cache_clear()
        constructor.side_effect = [RuntimeError("failed load"), fake_model]
        with check.assertRaises(RuntimeError):
            load_bge_model(str(root), "cpu", False)
        check.assertIs(load_bge_model(str(root), "cpu", False), fake_model)
    _load_bge_model_cached.cache_clear()
    passed.append("8线程首次并发仅构造一次/本地归一化参数/初始化失败后可重试")

    bge = replace(settings, bge_model_path=str(root), llm_base="https://llm.example/v1", llm_key="test")
    spec = item_collection_schema(bge)
    check.assertEqual([i["metricType"] for i in spec["indexParams"]], ["IP", "IP"])
    check.assertEqual(spec["schema"]["functions"], [])
    description = {"description": spec["description"], "autoId": False, "enableDynamicField": False,
                   "fields": [{"name": e["fieldName"], "type": e["dataType"], "primaryKey": e.get("isPrimary", False),
                               "params": [{"key": k, "value": v} for k, v in e.get("elementTypeParams", {}).items()]}
                              for e in spec["schema"]["fields"]],
                   "indexes": [{"fieldName": "dense", "metricType": "IP"}, {"fieldName": "sparse", "metricType": "IP"}]}
    with patch("kb.import_process.item_services.milvus_request", side_effect=[{"has": True}, description]):
        ensure_item_collection(bge, MagicMock())
    description["indexes"][0]["metricType"] = "COSINE"
    with patch("kb.import_process.item_services.milvus_request", side_effect=[{"has": True}, description]):
        with check.assertRaisesRegex(RuntimeError, "索引不匹配"):
            ensure_item_collection(bge, MagicMock())
    passed.append("BGE双IP索引/无BM25函数/已存在COSINE索引拒绝覆盖")

    state = {"task_id": "bge-test", "source_path": root / "a.md", "file_title": "设备", "chunks": [{"chunk_id": "c1", "content": "设备说明"}]}
    snapshot = deepcopy(state)
    with patch("kb.import_process.node_item_name_recognition.recognize_item_name", return_value=("网关", [], "llm", [])), \
         patch("kb.import_process.bge_embeddings.encode_bge_texts", return_value={"dense": vectors["dense"][:1], "sparse": vectors["sparse"][:1]}) as encoder:
        update = node_item_name_recognition(state, settings=bge, output_dir=root / "output")
        check.assertEqual(state, snapshot)
        check.assertEqual(update["item_dense_vector"], vectors["dense"][0])
        check.assertEqual(update["item_sparse_vector"], vectors["sparse"][0])
        check.assertTrue(update["item_sparse"]["generated"])
        check.assertEqual(update["item_storage_status"], "pending_config")
        check.assertEqual(update["item_missing_settings"], ["MILVUS_URI"])
        check.assertEqual(encoder.call_count, 2)
        encoder.assert_any_call(["网关\n设备说明"], replace(bge, bge_max_length=bge.bge_chunk_max_length))
        encoder.assert_any_call(["网关"], bge)
        check.assertEqual(update["chunk_embedding_status"], "complete")
        check.assertEqual(update["chunks"][0]["dense_vector"], vectors["dense"][0])
        backup = json.loads(update["item_result_path"].read_text(encoding="utf-8"))
        check.assertEqual(backup["item_sparse_vector"], {"7": 3.0, "8": 4.0})
        with patch("kb.import_process.node_item_name_recognition.upsert_item_record", side_effect=RuntimeError("unavailable")):
            update = node_item_name_recognition(state, settings=replace(bge, milvus_uri="http://db.example:19530"), output_dir=root / "output")
        check.assertEqual(update["item_storage_status"], "failed")
        check.assertTrue(update["item_sparse"]["generated"])
        with patch("kb.import_process.node_item_name_recognition.upsert_item_record") as upsert:
            update = node_item_name_recognition(state, settings=replace(bge, milvus_uri="http://db.example:19530"), output_dir=root / "output")
        check.assertEqual(update["item_storage_status"], "stored")
        check.assertEqual(upsert.call_args.args[0]["sparse"], vectors["sparse"][0])
        json.dumps(upsert.call_args.args[0], allow_nan=False)
    passed.append("节点读取批量格式/状态不变/JSON备份/缺服务待配置/失败保留向量/模拟入库含Sparse")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组 BGE 适配检查；模型及数据库模拟，不代表真实 Milvus 验收。")
