"""进程内全局 Milvus 连接及 Dense/Sparse 加权检索；导入时不连接服务器。"""

from contextlib import contextmanager, nullcontext
from contextvars import copy_context
from copy import deepcopy
import logging
import math
from numbers import Integral, Real
from pathlib import Path
import re
from threading import Event, RLock, Thread
import time
import traceback

import numpy as np
from pymilvus import AnnSearchRequest, MilvusClient, WeightedRanker

from kb.import_process.item_services import ItemRecognitionConfig, load_item_config
from workflow_logging import logger, log_step


class _SDKLogFilter(logging.Filter):
    def filter(self, record):
        """SDK 原始错误可能带过滤表达式/服务响应；仅保留级别与代码位置。"""
        record.msg = "Milvus SDK 日志 | 位置=%s:%s:%s"
        record.args = (Path(record.pathname).name, record.lineno, record.funcName)
        record.exc_info = record.exc_text = record.stack_info = None
        return True


_sdk_filter = _SDKLogFilter()
_sdk_filter_lock = RLock()


@contextmanager
def _sdk_operation(operation):
    """SDK 操作期间每 15 秒提示等待，脱敏 SDK 日志并记录安全异常位置。"""
    with _sdk_filter_lock:
        names = [name for name in list(logging.Logger.manager.loggerDict) if name.startswith("pymilvus.")]
        for name in ["pymilvus", *names]:
            sdk_logger = logging.getLogger(name)
            if _sdk_filter not in sdk_logger.filters:
                sdk_logger.addFilter(_sdk_filter)
    stopped = Event()
    started = time.monotonic()

    def progress():
        while not stopped.wait(15):
            logger.info("[%s] 等待服务器 | 已耗时=%.1fs", operation, time.monotonic() - started)

    worker = Thread(target=copy_context().run, args=(progress,), daemon=True)
    worker.start()
    try:
        yield
    except Exception as error:
        locations = " -> ".join(
            f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
            for frame in traceback.extract_tb(error.__traceback__)
        )
        logger.error("[%s] 失败 | 耗时=%.2fs | 异常类型=%s | 位置=%s",
                     operation, time.monotonic() - started, type(error).__name__, locations)
        raise
    finally:
        stopped.set()
        worker.join()


def _validate_limit(limit):
    """Milvus 单路与最终 top-k 的公共边界校验。"""
    if type(limit) is not int or not 1 <= limit <= 16384:
        raise ValueError("limit 必须是 1 至 16384 的整数")
    return limit


@log_step
def build_hybrid_search_requests(dense_vector, sparse_vector, dense_params=None,
                                 sparse_params=None, expr=None, limit=5, *, dense_limit=None, sparse_limit=None):
    """生成 [dense_req, sparse_req]；通用默认 COSINE/IP，显式参数须匹配索引。"""
    _validate_limit(limit)
    dense_limit = _validate_limit(limit if dense_limit is None else dense_limit)
    sparse_limit = _validate_limit(limit if sparse_limit is None else sparse_limit)
    if expr is not None and not isinstance(expr, str):
        raise ValueError("expr 必须为字符串或 None")
    dense_array = np.asarray(dense_vector)
    if (dense_array.ndim != 1 or not dense_array.size or dense_array.dtype.kind not in "fiu"
            or not np.isfinite(dense_array).all() or not np.any(dense_array)
            or np.any(np.abs(dense_array.astype(np.float64)) > np.finfo(np.float32).max)):
        raise ValueError("dense_vector 必须为非空、有限、非零的一维数值向量")
    dense = dense_array.astype(float).tolist()
    if not isinstance(sparse_vector, dict) or not sparse_vector:
        raise ValueError("sparse_vector 必须为非空字典")
    sparse = {}
    seen = set()
    for key, value in sparse_vector.items():
        if isinstance(key, (bool, np.bool_)) or not (
            isinstance(key, Integral) or (isinstance(key, str) and re.fullmatch(r"[0-9]+", key))
        ):
            raise ValueError("稀疏索引必须为整数或十进制整数字符串")
        index = int(key)
        if not 0 <= index < 2**32 - 1 or index in seen:
            raise ValueError("稀疏索引越界或转换后重复")
        seen.add(index)
        if (isinstance(value, (bool, np.bool_)) or not isinstance(value, Real)
                or not math.isfinite(value) or not 0 <= value <= np.finfo(np.float32).max):
            raise ValueError("稀疏权重必须为有限非负数")
        if value:
            sparse[index] = float(value)
    if not sparse:
        raise ValueError("稀疏向量必须包含非零权重")
    params = []
    for supplied, default, allowed in ((dense_params, "COSINE", {"COSINE", "IP", "L2"}),
                                       (sparse_params, "IP", {"IP", "BM25"})):
        if supplied is not None and not isinstance(supplied, dict):
            raise ValueError("向量搜索参数必须为字典或 None")
        param = deepcopy(supplied) if supplied is not None else {}
        param.setdefault("metric_type", default)
        param.setdefault("params", {})
        if param["metric_type"] not in allowed or not isinstance(param["params"], dict):
            raise ValueError("metric_type 或 params 无效")
        params.append(param)
    logger.info("[build_hybrid_search_requests] 请求数=2 | Dense维度=%d | Sparse非零项=%d | 筛选=%s | 初筛=%d/%d",
                len(dense), len(sparse), bool(expr), dense_limit, sparse_limit)
    return [AnnSearchRequest([dense], "dense", params[0], dense_limit, expr=expr),
            AnnSearchRequest([sparse], "sparse", params[1], sparse_limit, expr=expr)]


def _prepare_hybrid_search(reqs, ranker_weights, norm_score, limit, output_fields, search_params):
    """验证融合参数并复制请求；ef 进入 Dense 请求，topk 映射最终 limit。"""
    _validate_limit(limit)
    if (not isinstance(reqs, (list, tuple)) or len(reqs) != 2
            or not all(isinstance(req, AnnSearchRequest) for req in reqs)
            or [req.anns_field for req in reqs] != ["dense", "sparse"]
            or any(len(req.data) != 1 for req in reqs)):
        raise ValueError("reqs 必须为单条查询的 [dense_req, sparse_req]")
    for req in reqs:
        _validate_limit(req.limit)
    if (not isinstance(ranker_weights, (list, tuple)) or len(ranker_weights) != 2
            or any(isinstance(w, (bool, np.bool_)) or not isinstance(w, Real)
                   or not math.isfinite(w) or not 0 <= w <= 1 for w in ranker_weights)
            or sum(ranker_weights) == 0):
        raise ValueError("两项权重必须在 [0, 1] 内且不能同时为零")
    if type(norm_score) is not bool:
        raise ValueError("norm_score 必须为布尔值")
    fields = ["item_name"] if output_fields is None else deepcopy(output_fields)
    if not isinstance(fields, list) or any(not isinstance(f, str) or not f.strip() for f in fields):
        raise ValueError("output_fields 必须是字段名列表")
    if search_params is not None and not isinstance(search_params, dict):
        raise ValueError("search_params 必须为字典或 None")
    options = deepcopy(search_params) if search_params is not None else {}
    if options.keys() - {"ef", "topk", "consistency_level", "offset", "round_decimal", "partition_names"}:
        raise ValueError("不支持的融合搜索参数；各路索引参数请放入 dense_params/sparse_params")
    if "topk" in options:
        topk = _validate_limit(options.pop("topk"))
        if limit != 5 and limit != topk:
            raise ValueError("topk 与显式 limit 冲突")
        limit = topk
    copied = deepcopy(list(reqs))
    if "ef" in options:
        ef = options.pop("ef")
        if type(ef) is not int or ef < copied[0].limit or ef > 32768:
            raise ValueError("ef 必须是不小于 Dense 单路 limit 且不大于 32768 的整数")
        copied[0].param.setdefault("params", {})["ef"] = ef
    if any(req.limit < limit for req in copied):
        logger.warning("[hybrid_search] 单路候选数量小于最终数量，返回结果可能不足")
    return copied, WeightedRanker(*(float(w) for w in ranker_weights), norm_score=norm_score), limit, fields, options


@log_step
def hybrid_search(client, collection_name, reqs, ranker_weights=(0.5, 0.5),
                  norm_score=True, limit=5, output_fields=None, search_params=None, *, timeout=30, version_settings=None):
    """调用 SDK 加权融合；返回 List[List[dict]]，连接/服务搜索失败返回 None。

    本地参数错误抛出 ValueError，避免将编程错误误判为没有命中。
    ef 用于 Dense 请求；topk 为最终 limit 的别名，默认值以外的冲突会拒绝。
    """
    if not isinstance(collection_name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,254}", collection_name):
        raise ValueError("collection_name 无效")
    if isinstance(timeout, bool) or not isinstance(timeout, Real) or not math.isfinite(timeout) or not 1 <= timeout <= 300:
        raise ValueError("timeout 必须为 1 至 300 秒")
    prepared, ranker, final_limit, fields, options = _prepare_hybrid_search(
        reqs, ranker_weights, norm_score, limit, output_fields, search_params)
    logger.info("[hybrid_search] 加权融合 | 请求数=2 | 权重=%s | 评分归一化=%s | 最终数量=%d",
                tuple(float(w) for w in ranker_weights), norm_score, final_limit)
    try:
        from kb.milvus_versions import VersionRegistry
        settings = version_settings or load_item_config()
        guard = nullcontext(None)
        if collection_name == settings.milvus_chunk_collection:
            if output_fields is None:
                fields = ["pk", "file_title", "item_name", "content"]
            registry = VersionRegistry(settings)
            registry.bootstrap(client)
            guard = registry.search_filter()
        with guard as active_expr, _sdk_operation("hybrid_search_rpc"):
            if active_expr is not None:
                prepared = [AnnSearchRequest(req.data, req.anns_field, req.param, req.limit,
                    expr=f"({req.expr}) and ({active_expr})" if req.expr else active_expr,
                    expr_params=req.expr_params) for req in prepared]
                options["consistency_level"] = "Strong"
            result = client.hybrid_search(collection_name=collection_name, reqs=prepared, ranker=ranker,
                                          limit=final_limit, output_fields=fields, timeout=timeout, **options)
    except Exception:
        return None
    logger.info("[hybrid_search] 查询完成 | 查询数=%d | 命中数=%d", len(result), sum(len(rows) for rows in result))
    return result


class MilvusClientManager:
    """全局实例使用的连接管理类；一个管理器持有一个 SDK 客户端，可显式隔离测试。"""

    def __init__(self, settings: ItemRecognitionConfig | None = None):
        self._settings = settings
        self._client = None
        self._identity = None
        self._lock = RLock()

    @log_step
    def get_client(self, settings: ItemRecognitionConfig | None = None):
        """第一次使用才连接；并发初始化只执行一次，失败不缓存，配置变更须先 close。"""
        with self._lock:
            settings = settings or self._settings or load_item_config()
            if not settings.milvus_uri:
                raise ValueError("请配置 MILVUS_URI")
            identity = (settings.milvus_uri, settings.milvus_token, settings.milvus_database, settings.timeout)
            if self._client is not None:
                if identity != self._identity:
                    raise ValueError("Milvus 连接配置已变更，请先 close 后再使用")
                logger.debug("[get_client] 复用已初始化连接")
                return self._client
            with _sdk_operation("milvus_connect"):
                client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token,
                                      db_name=settings.milvus_database, timeout=settings.timeout)
            self._client, self._identity = client, identity
            logger.info("[get_client] 连接初始化完成")
            return client

    @log_step
    def build_hybrid_search_requests(self, dense_vector, sparse_vector, dense_params=None,
                                     sparse_params=None, expr=None, limit=5, *, dense_limit=None, sparse_limit=None):
        """项目 BGE-M3 默认 IP/IP；非 BGE 模式须显式提供兼容的 Sparse 参数。"""
        settings = self._settings or load_item_config()
        if settings.embedding_dimension and len(dense_vector) != settings.embedding_dimension:
            raise ValueError("Dense 向量维度与项目配置不一致")
        if settings.embedding_backend != "bge_m3" and sparse_params is None:
            raise ValueError("当前 API 后端使用 BM25 文本索引，本向量接口须显式提供兼容 sparse_params")
        return build_hybrid_search_requests(dense_vector, sparse_vector,
                                            {"metric_type": "IP"} if dense_params is None and settings.embedding_backend == "bge_m3" else dense_params,
                                            sparse_params, expr, limit,
                                            dense_limit=dense_limit, sparse_limit=sparse_limit)

    @log_step
    def hybrid_search(self, reqs, collection_name=None, ranker_weights=(0.5, 0.5),
                      norm_score=True, limit=5, output_fields=None, search_params=None):
        """使用托管连接与配置集合检索；锁保证内部查询期间 close 不会断开连接。"""
        with self._lock:
            settings = self._settings or load_item_config()
            # 先验证，保证参数错误不会触发网络请求。
            _prepare_hybrid_search(reqs, ranker_weights, norm_score, limit, output_fields, search_params)
            try:
                client = self.get_client()
            except ValueError:
                raise
            except Exception:
                return None
            return hybrid_search(client, collection_name or settings.milvus_collection, reqs,
                                  ranker_weights, norm_score, limit, output_fields, search_params,
                                  timeout=settings.timeout, version_settings=settings)

    @log_step
    def close(self):
        """幂等关闭当前连接；关闭成功后下次使用会重新创建。"""
        with self._lock:
            if self._client is not None:
                with _sdk_operation("milvus_close"):
                    self._client.close()
                self._client = self._identity = None
                logger.info("[close] 已关闭连接")


# Python 模块缓存保证同一进程所有导入者复用此实例；不同进程各有一个连接。
milvus_client = MilvusClientManager()


def get_milvus_client():
    """返回全局实例持有的原生 SDK 客户端；应用退出时由 milvus_client.close() 关闭。"""
    return milvus_client.get_client()
