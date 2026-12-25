"""共享 GPU 的准入顺序与可重入模型锁。网络和事件循环不等待 GPU。"""
from collections import deque
from contextlib import contextmanager
import os
from threading import Condition, RLock, get_ident

inference_lock = RLock()


class GpuTurns:
    """只给已登记的内部推理让行。连续服务一批回调后让最早的商品任务执行。"""

    def __init__(self, burst):
        if type(burst) is not int or not 0 <= burst <= 32:
            raise ValueError("ZG_GPU_PRIORITY_BURST 需在 0 到 32 之间")
        self.burst = burst
        self.condition = Condition()
        self.products = deque()
        self.callbacks = set()
        self.owner = None
        self.streak = 0

    def reserve(self):
        # 在进入单线程执行器前登记，避免两次回调之间被大量商品请求抢先。
        if not self.burst:
            return None
        ticket = object()
        with self.condition:
            self.callbacks.add(ticket)
        return ticket

    def cancel(self, ticket):
        if ticket is not None:
            with self.condition:
                self.callbacks.discard(ticket)
                self.condition.notify_all()

    @contextmanager
    def turn(self, ticket=None):
        thread = get_ident()
        # 回调里的 score_pairs 也使用该入口，嵌套调用沿用外层的轮次。
        if not self.burst or self.owner == thread:
            yield
            return
        with self.condition:
            if ticket is None:
                queued = object()
                self.products.append(queued)
                try:
                    self.condition.wait_for(lambda: self.owner is None and self.products[0] is queued
                                             and (not self.callbacks or self.streak >= self.burst))
                except BaseException:
                    self.products.remove(queued)
                    self.condition.notify_all()
                    raise
                self.products.popleft()
                self.streak = 0
            else:
                if ticket not in self.callbacks:
                    raise RuntimeError("内部推理任务未登记")
                self.condition.wait_for(lambda: self.owner is None and
                                         (not self.products or self.streak < self.burst))
                self.callbacks.remove(ticket)
                self.streak = self.streak + 1 if self.products else 0
            self.owner = thread
        try:
            yield
        finally:
            with self.condition:
                self.owner = None
                self.condition.notify_all()


# 独立脚本和未开启共享推理的部署继续只用原模型锁。设为 0 可关闭调度。
gpu_turns = GpuTurns(int(os.getenv("ZG_GPU_PRIORITY_BURST") or
                         ("3" if os.getenv("ZG_TEI_SECRET") else "0")))
