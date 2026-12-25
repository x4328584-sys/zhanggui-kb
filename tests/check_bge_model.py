"""真实本地 BGE-M3 推理验证；不调用聊天模型或数据库。"""

import json
import math
from dataclasses import replace
from pathlib import Path
import sys

from dotenv import load_dotenv

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from kb.import_process.item_services import load_item_config
from kb.import_process.bge_embeddings import encode_bge_text, encode_bge_texts, load_bge_model
from workflow_logging import configure_logging, logger

load_dotenv(root / ".env", override=False)
configure_logging(root / "outputs/environment")
settings = load_item_config()
if settings.embedding_backend != "bge_m3":
    raise ValueError("该检查要求 ITEM_EMBEDDING_BACKEND=bge_m3")
# 两条短文本实际同批运行，覆盖模型内部按长度排序后的顺序恢复。
# 仅调整本次测试配置，不修改 .env。
settings = replace(settings, bge_batch_size=2)
results = []
texts = ["迅饶网关\nX2VIEW 网关", "小米温湿度传感器"]
vectors = encode_bge_texts(texts, settings)
json.dumps(vectors, allow_nan=False)
for dense, sparse in zip(vectors["dense"], vectors["sparse"], strict=True):
    norm = math.sqrt(sum(value * value for value in dense))
    if (len(dense) != 1024 or not sparse or not math.isclose(norm, 1, abs_tol=1e-6)
            or any(type(value) is not float for value in dense)
            or any(type(key) is not int or type(value) is not float for key, value in sparse.items())):
        raise AssertionError("BGE-M3 真实推理输出检查失败")
    results.append({"dense_dimension": len(dense), "sparse_nonzero": len(sparse), "dense_norm": norm})
single_dense, single_sparse = encode_bge_text(texts[0], settings)
if any(abs(a - b) > 0.01 for a, b in zip(single_dense, vectors["dense"][0], strict=True)) or set(single_sparse) != set(vectors["sparse"][0]):
    raise AssertionError("单条与批量结果不一致")
info = load_bge_model.cache_info()
if info.misses != 1 or info.hits < 1:
    raise AssertionError("模型缓存复用检查失败")
report = {"status": "PASS", "backend": settings.embedding_backend, "device": settings.bge_device,
          "use_fp16": settings.bge_fp16, "model_path": settings.bge_model_path,
          "batch_size": settings.bge_batch_size, "max_length": settings.bge_max_length,
          "outputs": results, "model_loads": info.misses, "model_cache_hits": info.hits,
          "milvus_tested": False}
destination = root / "outputs/environment/bge_model.json"
destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
logger.info("[check_bge_model] 真实双向量与模型复用检查通过 | 报告=%s", destination)
print(json.dumps(report, ensure_ascii=False, indent=2))
