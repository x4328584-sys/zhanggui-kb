"""并发摘要离线验证；不调用真实模型或存储，不加载 .env。"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import threading
import time
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from image_processing import (ImageConfig, TokenBucket, get_shared_image_limiter,
                              load_image_config, summarize_image_assets)
from workflow_logging import _run_id

check = TestCase()
config = ImageConfig('https://concurrency.example/v1', 'fake-secret', 'vision',
                     'https://storage.example', 'access', 'secret', 'test-bucket',
                     'https://storage.example/test-bucket', requests_per_minute=6000)
assets = {str(i): {'data': bytes([i]), 'mime': 'image/png'} for i in range(6)}
original = deepcopy(assets)


class Session:
    instances = []

    def __init__(self):
        self.owner = threading.get_ident()
        self.closed = False
        self.calls = 0
        self.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        check.assertEqual(self.owner, threading.get_ident())
        self.closed = True


def check_parallelism(workers):
    barrier = threading.Barrier(workers)
    lock = threading.Lock()
    active = maximum = 0
    contexts = []
    Session.instances = []

    def summarize(asset, settings, limiter, session):
        nonlocal active, maximum
        check.assertEqual(threading.get_ident(), session.owner)
        check.assertIs(limiter, bucket)
        contexts.append(_run_id.get())
        session.calls += 1
        with lock:
            active += 1
            maximum = max(maximum, active)
        if session.calls == 1:
            barrier.wait(timeout=3)
        # 故意乱序返回，检查摘要仍对应原图片哈希。
        time.sleep(0.01 * (3 - asset['data'][0] % 3))
        with lock:
            active -= 1
        return 'summary-' + str(asset['data'][0])

    bucket = TokenBucket(6000)
    token = _run_id.set('concurrency-test')
    try:
        with patch('image_processing.requests.Session', Session), patch('image_processing.summarize_image', summarize):
            result = summarize_image_assets(assets, replace(config, concurrency=workers), bucket)
    finally:
        _run_id.reset(token)
    check.assertEqual(maximum, workers)
    check.assertEqual(result, {str(i): f'summary-{i}' for i in range(6)})
    check.assertEqual(list(result), list(assets))
    check.assertEqual(assets, original)
    check.assertEqual(contexts, ['concurrency-test'] * 6)
    check.assertEqual(len(Session.instances), workers)
    check.assertTrue(all(s.closed for s in Session.instances))
    check.assertTrue(any(s.calls > 1 for s in Session.instances))


for workers in (1, 2, 3):
    check_parallelism(workers)
print('PASS: 1/2/3并发上限、乱序对应、会话隔离复用关闭、输入不变、日志运行编号')

env = {'VL_BASE_URL': config.vl_base_url, 'VL_API_KEY': config.vl_api_key, 'VL_MODEL': config.vl_model,
       'MINIO_ENDPOINT': config.minio_endpoint, 'MINIO_ACCESS_KEY': config.minio_access_key,
       'MINIO_SECRET_KEY': config.minio_secret_key, 'MINIO_BUCKET': config.minio_bucket,
       'MINIO_PUBLIC_BASE_URL': config.minio_public_base_url}
check.assertEqual(load_image_config(env).concurrency, 2)
for invalid in ('0', '4', '-1', '2.5', 'bad'):
    with check.assertRaises(ValueError):
        load_image_config({**env, 'VL_CONCURRENCY': invalid})
for invalid in (True, 0, 4):
    with check.assertRaises(ValueError):
        summarize_image_assets(assets, replace(config, concurrency=invalid), TokenBucket(6000))
with ThreadPoolExecutor(max_workers=3) as executor:
    shared = list(executor.map(lambda _: get_shared_image_limiter(config), range(6)))
check.assertTrue(all(b is shared[0] for b in shared))
with check.assertRaises(ValueError):
    get_shared_image_limiter(replace(config, requests_per_minute=30))
check.assertIsNot(get_shared_image_limiter(replace(config, vl_model='other')), shared[0])
print('PASS: 配置边界、默认2并发、跨任务共享限流及配额冲突拒绝')

# 实际线程同时争用一个桶；记录发放时间，验证请求没有按线程倍增。
bucket = TokenBucket(600)  # 0.1秒一个令牌，整个检查约0.5秒。
times = []
def acquire():
    bucket.acquire()
    times.append(time.monotonic())
with ThreadPoolExecutor(max_workers=3) as executor:
    list(executor.map(lambda _: acquire(), range(6)))
times.sort()
check.assertTrue(all(b - a >= 0.085 for a, b in zip(times, times[1:])))
print('PASS: 并发请求共同遵守平滑限流')

# 一个工作线程失败，另一个仍在HTTP等待中；停止领取剩余图片且等待会话关闭。
barrier = threading.Barrier(2)
release = threading.Event()
failure_observed = threading.Event()
started = []
Session.instances = []
def fail_one(asset, settings, limiter, session):
    index = asset['data'][0]
    started.append(index)
    barrier.wait(timeout=3)
    if index == 0:
        raise RuntimeError('simulated-failure')
    check.assertTrue(release.wait(timeout=3))
    return 'remaining-inflight-result'

with patch('image_processing.requests.Session', Session), patch('image_processing.summarize_image', fail_one), patch(
    'image_processing.logger.warning', side_effect=lambda *a, **k: failure_observed.set()
):
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(summarize_image_assets, assets, config, TokenBucket(6000))
        try:
            check.assertTrue(failure_observed.wait(timeout=3))
            check.assertFalse(future.done())
        finally:
            release.set()
        with check.assertRaisesRegex(RuntimeError, 'simulated-failure'):
            future.result(timeout=3)
check.assertEqual(sorted(started), [0, 1])
check.assertTrue(all(s.closed for s in Session.instances))
check.assertEqual(assets, original)
print('PASS: 单张失败停止新任务、等待在途调用退出、不返回部分结果、资源关闭')

# 仅演示调度收益，不将模拟耗时当作线上模型性能。
durations = {}
def simulated_io(asset, settings, limiter, session):
    time.sleep(0.04)
    return 'summary'
with patch('image_processing.requests.Session', Session), patch('image_processing.summarize_image', simulated_io):
    for workers in (1, 2, 3):
        start = time.perf_counter()
        summarize_image_assets(assets, replace(config, concurrency=workers), TokenBucket(6000))
        durations[workers] = round(time.perf_counter() - start, 3)
print(f'模拟I/O调度耗时（非真实API测速）: {durations}')
