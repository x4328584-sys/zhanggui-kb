"""客户端离线检查：不访问远程服务，不输出业务正文与凭据。"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import io
import logging
from pathlib import Path
import sys
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb import milvus_client as module
from kb.import_process.item_services import ItemRecognitionConfig

check = TestCase()
passed = []
settings = ItemRecognitionConfig(milvus_uri="http://127.0.0.1:19530", milvus_token="test-only",
                                 embedding_backend="bge_m3", embedding_dimension=1024)
dense = [1.] + [0.] * 1023
sparse = {np.int64(7): np.float32(2), "8": 1., 9: 0.}
params = {"metric_type": "IP", "params": {"ef": 10}}
requests = module.build_hybrid_search_requests(dense, sparse, params, expr='id == "example"')
check.assertEqual([r.anns_field for r in requests], ["dense", "sparse"])
check.assertEqual(requests[0].data, [dense])
check.assertEqual(requests[1].data, [{7: 2., 8: 1.}])
check.assertTrue(all(type(k) is int and type(v) is float for k, v in requests[1].data[0].items()))
check.assertEqual(requests[0].expr, requests[1].expr)
requests[0].param["params"]["ef"] = 20
check.assertEqual(params["params"]["ef"], 10)
check.assertEqual(module.build_hybrid_search_requests([1.], {1: 2.})[0].param["metric_type"], "COSINE")
passed.append("请求顺序/单查询/过滤/NumPy与JSON键/复制隔离/COSINE通用默认")

for bad_dense in ([], [[1]], [0], [True], [float("nan")], [float("inf")], [1e100], ["1"]):
    with check.assertRaises(ValueError):
        module.build_hybrid_search_requests(bad_dense, {1: 1.})
for bad_sparse in ({}, {True: 1}, {1.5: 1}, {1: -1}, {1: True}, {1: float("nan")},
                   {1: 0}, {2**32-1: 1}, {1: 1, "1": 2}, {"x": 2}):
    with check.assertRaises(ValueError):
        module.build_hybrid_search_requests([1], bad_sparse)
passed.append("异常向量/索引边界/重复键/空向量拒绝")

client = MagicMock()
client.hybrid_search.return_value = [[{"id": "example", "entity": {"item_name": "test"}}]]
before = deepcopy(requests[0].param)
result = module.hybrid_search(client, "items", requests, (0.7, 0.3), False,
                              search_params={"ef": 30, "topk": 3, "consistency_level": "Strong"})
kwargs = client.hybrid_search.call_args.kwargs
check.assertEqual(kwargs["ranker"].dict()["params"], {"weights": [0.7, 0.3], "norm_score": False})
check.assertEqual(kwargs["reqs"][0].param["params"]["ef"], 30)
check.assertNotIn("ef", kwargs["reqs"][1].param["params"])
check.assertEqual(kwargs["limit"], 3)
check.assertEqual(kwargs["output_fields"], ["item_name"])
check.assertEqual(kwargs["consistency_level"], "Strong")
check.assertNotIn("search_params", kwargs)
check.assertEqual(requests[0].param, before)
check.assertEqual(len(result[0]), 1)
passed.append("融合权重顺序/norm_score/ef与topk正确路由/输入不修改")

for options in ({"ranker_weights": (0, 0)}, {"ranker_weights": (1.1, 0)},
                {"ranker_weights": (True, 1)}, {"ranker_weights": (float("nan"), 1)},
                {"ranker_weights": (1,)}, {"norm_score": 1}, {"limit": False},
                {"limit": 0}, {"output_fields": "item_name"}, {"search_params": {"unsupported": 1}},
                {"search_params": {"ef": 1}}, {"limit": 2, "search_params": {"topk": 3}},
                {"timeout": 0}):
    client.reset_mock()
    with check.assertRaises(ValueError):
        module.hybrid_search(client, "items", requests, **options)
    client.hybrid_search.assert_not_called()
with check.assertRaises(ValueError):
    module.hybrid_search(client, "items", list(reversed(requests)))
passed.append("权重/数量/参数校验先于网络请求")

stream = io.StringIO()
handler = logging.StreamHandler(stream)
module.logger.addHandler(handler)
sdk_log = logging.getLogger("pymilvus.decorators")
sdk_log.addHandler(handler)
secret_marker = "SENSITIVE_QUERY_OR_PASSWORD"

def fail_search(**kwargs):
    sdk_log.error("RPC error %s", secret_marker, exc_info=True)
    raise RuntimeError(secret_marker)

try:
    client.hybrid_search.side_effect = fail_search
    check.assertIsNone(module.hybrid_search(client, "items", requests))
    check.assertNotIn(secret_marker, stream.getvalue())
    check.assertIn("RuntimeError", stream.getvalue())
    client.hybrid_search.side_effect = None
    client.hybrid_search.return_value = [[]]
    check.assertEqual(module.hybrid_search(client, "items", requests), [[]])
finally:
    module.logger.removeHandler(handler)
    sdk_log.removeHandler(handler)
passed.append("服务错误返回None/无命中保留嵌套空列表/SDK与项目异常日志脱敏")

manager = module.MilvusClientManager(settings)
barrier = Barrier(8)
with patch.object(module, "MilvusClient") as constructor:
    def get_concurrently(_):
        barrier.wait(timeout=5)
        return manager.get_client()
    with ThreadPoolExecutor(max_workers=8) as pool:
        instances = list(pool.map(get_concurrently, range(8)))
    check.assertTrue(all(item is instances[0] for item in instances))
    constructor.assert_called_once()
    manager.close()
    manager.close()
    instances[0].close.assert_called_once()
    manager.get_client()
    check.assertEqual(constructor.call_count, 2)
passed.append("8线程只初始化一次/重复关闭幂等/关闭后重建")

manager = module.MilvusClientManager(settings)
with patch.object(module, "MilvusClient", side_effect=[RuntimeError("private"), MagicMock()]) as constructor:
    check.assertIsNone(manager.hybrid_search(requests))
    check.assertIsNotNone(manager.get_client())
    check.assertEqual(constructor.call_count, 2)
passed.append("连接失败不缓存/下次调用可重新初始化")

manager = module.MilvusClientManager()
with patch.object(module, "load_item_config", return_value=settings) as config, patch.object(module, "MilvusClient") as constructor:
    first = manager.get_client()
    config.return_value = replace(settings, milvus_token="changed-test-only")
    with check.assertRaises(ValueError):
        manager.get_client()
    constructor.assert_called_once()
    manager.close()
    manager.get_client()
    check.assertEqual(constructor.call_count, 2)
passed.append("配置变更不静默复用旧连接/显式关闭后允许切换")

manager = module.MilvusClientManager(settings)
check.assertEqual(manager.build_hybrid_search_requests(dense, sparse)[0].param["metric_type"], "IP")
with check.assertRaises(ValueError):
    manager.build_hybrid_search_requests([1], sparse)
with patch.object(module, "milvus_client", manager), patch.object(module, "MilvusClient") as constructor:
    check.assertIs(module.get_milvus_client(), module.get_milvus_client())
    constructor.assert_called_once()
passed.append("项目BGE默认IP/维度检查/全局获取函数复用")

entered, release = Event(), Event()
manager = module.MilvusClientManager(settings)
client = MagicMock()

def blocking_search(**kwargs):
    entered.set()
    if not release.wait(5):
        raise RuntimeError("test timeout")
    return [[]]

client.hybrid_search.side_effect = blocking_search
with patch.object(module, "MilvusClient", return_value=client):
    with ThreadPoolExecutor(max_workers=2) as pool:
        search = pool.submit(manager.hybrid_search, requests)
        check.assertTrue(entered.wait(5))
        close = pool.submit(manager.close)
        client.close.assert_not_called()
        release.set()
        check.assertEqual(search.result(timeout=5), [[]])
        close.result(timeout=5)
    client.close.assert_called_once()
passed.append("托管查询期间关闭等待/查询完成后释放连接")

for name in passed:
    print("PASS:", name)
print(f"PASS: {len(passed)} groups")
