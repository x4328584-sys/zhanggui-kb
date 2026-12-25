"""切片增强向量：批次原子性、失败继续、顺序绑定、日志脱敏和状态隔离。"""

from copy import deepcopy
from dataclasses import replace
import io
import json
import logging
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.import_process.chunk_embeddings import vectorize_document_chunks
from kb.import_process.item_services import ItemRecognitionConfig, load_item_config
from workflow_logging import logger


def vectors(count, start=0):
    return {"dense": [[float(j == i+start) for j in range(1024)] for i in range(count)],
            "sparse": [{i+start: 0.5} for i in range(count)]}


check = TestCase()
passed = []
settings = ItemRecognitionConfig(embedding_backend="bge_m3", embedding_dimension=1024, bge_batch_size=2)
chunks = [{"chunk_id": f"c{i}", "content": f"内容 {i}\n", "nested": {"keep": True}} for i in range(5)]
original = deepcopy(chunks)
target = "kb.import_process.bge_embeddings.encode_bge_texts"
with patch(target, side_effect=[vectors(2,0), vectors(2,2), vectors(1,4)]) as encode:
    result = vectorize_document_chunks(chunks, "商品A", settings)
check.assertEqual([call.args[0] for call in encode.call_args_list], [
    ["商品A\n"+c["content"] for c in chunks[:2]], ["商品A\n"+c["content"] for c in chunks[2:4]],
    ["商品A\n"+chunks[4]["content"]]])
check.assertTrue(all(c.args[1].bge_max_length == 2048 and c.args[1].bge_batch_size == 2 for c in encode.call_args_list))
check.assertEqual(settings.bge_max_length, 512)
check.assertEqual(result["chunk_embedding_status"], "complete")
check.assertEqual(result["chunk_embedding_stats"]["succeeded"], 5)
check.assertEqual(result["chunk_embedding_failed_ids"], [])
check.assertTrue(all(c["dense_vector"][i] == 1 and c["sparse_vector"] == {i:0.5} for i,c in enumerate(result["chunks"])))
result["chunks"][0]["nested"]["keep"] = False
check.assertEqual(chunks, original)
json.dumps(result, allow_nan=False)
passed.append("增强文本精确拼接/2+2+1分批/顺序绑定/独立长度配置/输入及配置不变/JSON序列化")

with patch(target, side_effect=[vectors(2), RuntimeError("PRIVATE_RESPONSE"), vectors(1,4)]) as encode:
    result = vectorize_document_chunks(chunks, "商品A", settings)
check.assertEqual(encode.call_count, 3)
check.assertEqual(result["chunk_embedding_status"], "partial")
check.assertEqual(result["chunk_embedding_failed_ids"], ["c2", "c3"])
check.assertEqual(result["chunks"][2:4], chunks[2:4])
check.assertEqual(result["chunk_embedding_stats"]["succeeded"], 3)
check.assertEqual(result["chunk_embedding_stats"]["failed"], 2)
check.assertEqual(result["chunk_embedding_stats"]["failed_batches"], 1)
check.assertIn("dense_vector", result["chunks"][4])
passed.append("中间批失败保留原数据/失败ID与数量准确/继续后续批次")

with patch(target, side_effect=[vectors(1), vectors(2,2), vectors(1,4)]):
    result = vectorize_document_chunks(chunks, "商品A", settings)
check.assertEqual(result["chunks"][:2], chunks[:2])
check.assertEqual(result["chunk_embedding_failed_ids"], ["c0", "c1"])
check.assertEqual(result["chunk_embedding_stats"]["succeeded"], 3)
passed.append("批结果行数不匹配整批失败/没有zip静默丢片或半批绑定")

bad = deepcopy(chunks)
bad[1]["content"] = None
with patch(target, side_effect=[vectors(2,2), vectors(1,4)]) as encode:
    result = vectorize_document_chunks(bad, "商品A", settings)
check.assertEqual(encode.call_count, 2)
check.assertEqual(result["chunks"][:2], bad[:2])
check.assertEqual(result["chunk_embedding_failed_ids"], ["c0", "c1"])
passed.append("单批含无效文本时跳过该批并继续其余批次")

stale = deepcopy(chunks)
stale[0]["dense_vector"] = [99]
stream = io.StringIO()
handler = logging.StreamHandler(stream)
logger.addHandler(handler)
try:
    with patch(target, side_effect=RuntimeError("PRIVATE_RESPONSE")):
        result = vectorize_document_chunks(stale, "PRIVATE_ITEM", settings)
finally:
    logger.removeHandler(handler)
check.assertEqual(result["chunk_embedding_status"], "failed")
check.assertEqual(result["chunks"], stale)
check.assertEqual(result["chunk_embedding_stats"]["failed"], 5)
check.assertNotIn("PRIVATE_RESPONSE", stream.getvalue())
check.assertNotIn("PRIVATE_ITEM", stream.getvalue())
check.assertIn("RuntimeError", stream.getvalue())
passed.append("全失败状态/保留已有数据不伪报成功/错误日志不含异常原文与商品名")

with patch(target) as encode:
    for bad_chunks in ([], None, [{"content":"x"}], [chunks[0], chunks[0]]):
        with check.assertRaises(ValueError):
            vectorize_document_chunks(bad_chunks, "商品A", settings)
    with check.assertRaises(ValueError):
        vectorize_document_chunks(chunks, "商品A", replace(settings, embedding_backend="api"))
    with check.assertRaises(ValueError):
        vectorize_document_chunks(chunks, " ", settings)
    encode.assert_not_called()
for value in ("0", "8193", "bad"):
    with check.assertRaises(ValueError):
        load_item_config({"BGE_M3_CHUNK_MAX_LENGTH": value})
check.assertEqual(load_item_config({}).bge_chunk_max_length, 2048)
passed.append("全局输入校验/后端限制/独立长度环境变量校验")

for name in passed:
    print("PASS:", name)
print(f"PASS: {len(passed)} groups")
