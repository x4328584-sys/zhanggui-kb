"""检查向量依赖和真实 GPU 运算，不下载模型权重，不连接数据库。"""

import argparse
import importlib.metadata
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from workflow_logging import configure_logging, logger

parser = argparse.ArgumentParser(description="验证 BGE-M3 / Milvus Python 依赖")
parser.add_argument("--require-cuda", action="store_true")
args = parser.parse_args()
output = Path(__file__).resolve().parents[1] / "outputs/environment"
configure_logging(output)
logger.info("[embedding_environment] 开始导入依赖")
try:
    import torch
    import torchvision
    import torchaudio
    import transformers
    from FlagEmbedding import BGEM3FlagModel
    from pymilvus import MilvusClient
    from pymilvus.model.hybrid import BGEM3EmbeddingFunction

    versions = {name: importlib.metadata.version(name) for name in
                ("torch", "torchvision", "torchaudio", "pymilvus", "pymilvus-model", "FlagEmbedding", "transformers")}
    logger.info("[embedding_environment] 全部依赖导入成功")
    available = torch.cuda.is_available()
    if args.require_cuda and not available:
        raise RuntimeError("CUDA 不可用")
    gpu = None
    if available:
        gpu = torch.cuda.get_device_name(0)
        reference = torch.arange(64, dtype=torch.float32).reshape(8, 8) / 64
        expected = reference @ reference.T
        device_input = reference.to(device="cuda", dtype=torch.float16)
        actual = (device_input @ device_input.T).float().cpu()
        torch.cuda.synchronize()
        if not torch.allclose(actual, expected, rtol=0.01, atol=0.01):
            raise RuntimeError("GPU FP16 运算结果不正确")
        logger.info("[embedding_environment] GPU FP16 矩阵运算通过 | GPU=%s | CUDA=%s", gpu, torch.version.cuda)
    report = {"status": "PASS", "python": sys.executable, "versions": versions,
              "cuda_available": available, "cuda_runtime": torch.version.cuda, "gpu": gpu,
              "gpu_fp16_matmul": "passed" if available else "not_run",
              "model_weights_downloaded_by_test": False, "milvus_server_tested": False}
    destination = output / "embedding_environment.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    logger.info("[embedding_environment] 验证完成 | 报告=%s", destination)
except Exception as exc:
    logger.error("[embedding_environment] 验证失败 | 异常类型=%s", type(exc).__name__)
    raise
