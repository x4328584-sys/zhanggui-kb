"""本机灰度观测，仅保存本轮数字与计数。普通启动不开启采集。"""
from contextlib import contextmanager
from contextvars import ContextVar
import re
from threading import Lock
from time import monotonic

from workflow_logging import logger


current = ContextVar("manual_metrics", default=None)


class Measurements:
    def __init__(self, *, request_usage=False):
        self.start = monotonic()
        self.request_usage = request_usage
        self.values = {}
        self.lock = Lock()

    def mark(self, name):
        self.values.setdefault(name, round((monotonic()-self.start)*1000, 2))

    def usage(self, data):
        if isinstance(data, dict):
            for name in ("prompt_tokens","completion_tokens"):
                if type(data.get(name)) is int and data[name] >= 0:
                    self.values[name] = data[name]

    def scores(self, docs, before, after, extras):
        """统计窗口提分且越过短正文的候选数，不改变排序和入选集合。"""
        changed = {i for i,_ in extras if after[i] > before[i]}
        short = [i for i,d in enumerate(docs) if d.get("source_type")=="milvus"
                 and len(d["text"])<=1200 and not re.search(r"<(?:table|td|tr|th)\b", d["text"], re.I)]
        crossings = sum(any(before[i]<before[j] and after[i]>after[j] for j in short) for i in changed)
        with self.lock:
            for k,n in (("windows",len(extras)),("raised",len(changed)),("overtook",crossings)):
                self.values[k] = self.values.get(k,0)+n

    def evidence(self, docs, answer):
        refs = {int(m) for m in re.findall(r"\[(\d{1,3})\]",answer)}
        neighbors = {i for i,d in enumerate(docs,1) if d.get("neighbor_of")}
        self.values.update(documents=len(docs), chars=sum(len(d["text"])+len(d.get("section_path",""))
                                                        for d in docs),
                           headings=sum(bool(d.get("section_path")) for d in docs),
                           neighbors=len(neighbors), neighbor_cited=len(neighbors & refs),
                           invalid_marker=any(i<1 or i>len(docs) for i in refs))


@contextmanager
def observe(profile, *, request_usage=False):
    meter = Measurements(request_usage=request_usage)
    token = current.set(meter)
    try:
        yield meter
    finally:
        current.reset(token)
        meter.mark("total_ms")
        logger.info("[manual.preview] 配置=%s | 本轮统计=%s",profile,meter.values)
