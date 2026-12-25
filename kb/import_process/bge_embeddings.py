"""本地 BGE-M3 推理：同一次编码同时获得 Dense 与学习型 Sparse。"""

from functools import lru_cache
import math
from numbers import Integral, Real
from pathlib import Path
from app.lm.gpu_gate import gpu_turns, inference_lock as _inference_lock
from typing import TypedDict

from workflow_logging import logger, log_step



class BGEVectorResult(TypedDict):
    dense: list[list[float]]
    sparse: list[dict[int, float]]


@lru_cache(maxsize=1)
@log_step
def _load_bge_model_cached(model_path: str, device: str, use_fp16: bool):
    """只从本地完整模型目录加载，缓存单个实例，不执行远程模型代码。"""
    import torch
    from FlagEmbedding import BGEM3FlagModel

    root = Path(model_path).expanduser().resolve(strict=True)
    for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "pytorch_model.bin",
                 "sparse_linear.pt", "colbert_linear.pt"):
        if not (root / name).is_file() or (root / name).stat().st_size == 0:
            raise ValueError(f"BGE-M3 模型文件缺失：{name}")
    if device.startswith("cuda"):
        if not torch.cuda.is_available():
            raise RuntimeError("BGE-M3 配置了 CUDA，但当前 GPU 不可用")
        index = int(device.split(":", 1)[1]) if ":" in device else 0
        if index >= torch.cuda.device_count():
            raise ValueError("BGE-M3 配置的 GPU 序号不存在")
    logger.info("[load_bge_model] 从本地加载 | 设备=%s | FP16=%s", device, use_fp16)
    return BGEM3FlagModel(str(root), devices=device, use_fp16=use_fp16, normalize_embeddings=True,
                          trust_remote_code=False, local_files_only=True)


@log_step
def load_bge_model(model_path: str, device: str, use_fp16: bool):
    """锁覆盖缓存检查和构造，避免同配置并发首次调用重复加载。"""
    with _inference_lock:
        root = str(Path(model_path).expanduser().resolve(strict=True))
        cached = _load_bge_model_cached.cache_info()
        model = _load_bge_model_cached(root, "cuda:0" if device == "cuda" else device, use_fp16)
        logger.debug("[load_bge_model] 缓存复用=%s", _load_bge_model_cached.cache_info().hits > cached.hits)
        return model


# 保留既有环境验证脚本使用的只读缓存统计接口。
load_bge_model.cache_info = _load_bge_model_cached.cache_info


def serialize_bge_vectors(output: dict, count: int) -> BGEVectorResult:
    """转原生 Python 类型；检查 Dense 单位范数，保留 Sparse 原始词权重。"""
    import numpy as np

    try:
        dense_array = np.asarray(output["dense_vecs"])
        sparse_rows = output["lexical_weights"]
        if dense_array.shape != (count, 1024) or dense_array.dtype.kind not in "fiu" or len(sparse_rows) != count:
            raise ValueError("返回行数不一致")
        dense_rows = dense_array.astype(np.float64).tolist()
        for row in dense_rows:
            if any(not math.isfinite(value) or abs(value) > 3.4e38 for value in row):
                raise ValueError("Dense 数值非法")
            norm = math.sqrt(math.fsum(value * value for value in row))
            if not math.isclose(norm, 1.0, abs_tol=0.02):
                raise ValueError("模型未返回单位 Dense 向量")
            # 消除 FP16 原生归一化产生的微小误差，使 IP 与余弦一致。
            row[:] = [value / norm for value in row]
        sparse_vectors = []
        for raw_sparse in sparse_rows:
            if not isinstance(raw_sparse, dict) or not raw_sparse:
                raise ValueError("稀疏输出不是非空字典")
            sparse = {}
            for key, value in raw_sparse.items():
                if isinstance(key, (bool, np.bool_)) or not (
                    isinstance(key, Integral) or isinstance(key, str) and key.isascii() and key.isdigit()
                ):
                    raise ValueError("稀疏索引非法")
                if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
                    raise ValueError("稀疏权重类型非法")
                index, weight = int(key), float(value)
                if (index < 0 or index >= 2**32 - 1 or index in sparse or not math.isfinite(weight)
                        or weight <= 0 or weight > 3.4e38):
                    raise ValueError("稀疏索引或权重非法")
                sparse[index] = weight
            sparse_vectors.append(sparse)
    except (TypeError, KeyError, IndexError, ValueError, OverflowError) as exc:
        raise RuntimeError("BGE-M3 返回无效 Dense/Sparse 向量") from exc
    logger.debug("[serialize_bge_vectors] 原生类型转换及归一化检查完成 | 行数=%d", count)
    return {"dense": dense_rows, "sparse": sparse_vectors}


@log_step
@gpu_turns.turn()
def encode_bge_texts(texts: list[str], settings) -> BGEVectorResult:
    """批量编码，返回可直接取 dense[0]/sparse[0] 的原生类型结果。"""
    if not isinstance(texts, list) or not texts or any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ValueError("BGE-M3 输入必须是非空文本列表，每项都必须是非空字符串")
    inputs = list(texts)
    with _inference_lock:
        model = load_bge_model(settings.bge_model_path, settings.bge_device, settings.bge_fp16)
        # 全批先校验，任意一项超长都不执行推理，防止静默截断和部分结果。
        for index, text in enumerate(inputs):
            tokenized = model.tokenizer(text, add_special_tokens=True, truncation=False)
            if len(tokenized["input_ids"]) > settings.bge_max_length:
                logger.warning("[encode_bge_texts] 输入超长 | 序号=%d | 最大token=%d", index, settings.bge_max_length)
                raise ValueError("文本超过 BGE_M3_MAX_LENGTH，请提高上限后重试，未截断文本")
        result: BGEVectorResult = {"dense": [], "sparse": []}
        for start in range(0, len(inputs), settings.bge_batch_size):
            batch = inputs[start:start + settings.bge_batch_size]
            output = model.encode(batch, batch_size=settings.bge_batch_size, max_length=settings.bge_max_length,
                                  return_dense=True, return_sparse=True, return_colbert_vecs=False)
            vectors = serialize_bge_vectors(output, len(batch))
            result["dense"].extend(vectors["dense"])
            result["sparse"].extend(vectors["sparse"])
            logger.info("[encode_bge_texts] 批次完成 | 已完成=%d/%d | Dense维度=1024 | Sparse非零项=%d",
                        len(result["dense"]), len(inputs), sum(len(row) for row in vectors["sparse"]))
    return result


@log_step
def encode_bge_text(text: str, settings) -> tuple[list[float], dict[int, float]]:
    """兼容原单文本调用，所有校验与推理复用批量入口。"""
    result = encode_bge_texts([text], settings)
    return result["dense"][0], result["sparse"][0]
