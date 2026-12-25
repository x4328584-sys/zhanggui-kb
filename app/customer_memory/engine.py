"""每个客户一个独立 Bank。召回只取文档 ID，权威正文始终从 MongoDB 获取。"""
import asyncio
import re
from datetime import datetime, timezone

import httpx

from workflow_logging import logger

MISSION = "仅用简体中文记录客户自述的在用产品、使用环境、购买偏好和未解决的售后现象。不得推测商品参数。"


class Engine:
    def __init__(self):
        self.client = httpx.AsyncClient(base_url="http://127.0.0.1:8888/v1/default/banks/",
                                        trust_env=False, timeout=90)
        self.ready = set()

    @staticmethod
    def bank(scope):
        if not re.fullmatch("[0-9a-f]{64}", scope):
            raise ValueError("客户标识无效")
        return "zg-" + scope

    async def retain(self, record):
        bank = self.bank(record["scope"])
        if bank not in self.ready:
            r = await self.client.put(bank, json={"retain_mission": MISSION, "observations_mission": MISSION,
                                                   "reflect_mission": MISSION})
            r.raise_for_status()
            self.ready.add(bank)
        doc = record["_id"]
        item = {"document_id": doc, "content": record["fact_text"], "update_mode": "replace",
                "timestamp": datetime.fromtimestamp(record["created"], timezone.utc).isoformat(),
                "metadata": {"document_id": doc, "category": record["category"]}}
        result = await self.client.post(bank + "/memories", json={"items": [item], "async": False})
        result.raise_for_status()
        if not result.json().get("success"):
            raise RuntimeError("写入失败")

    async def delete(self, scope, doc):
        path = self.bank(scope) + "/documents/" + doc
        result = await self.client.delete(path)
        if result.status_code != 404:
            result.raise_for_status()
        if (await self.client.get(path)).status_code != 404:
            raise RuntimeError("删除未确认")

    async def recall(self, scope, query):
        try:
            async with asyncio.timeout(4):
                result = await self.client.post(self.bank(scope) + "/memories/recall",
                    json={"query": query, "types": ["world", "experience"], "budget": "low", "max_tokens": 900})
                if result.status_code == 404:
                    return []
                result.raise_for_status()
                hits = result.json()["results"]
                ids = [hit.get("document_id") or (hit.get("metadata") or {}).get("document_id") for hit in hits]
                return list(dict.fromkeys(doc for doc in ids if isinstance(doc, str)))[:8]
        except (httpx.HTTPError, TimeoutError, KeyError, TypeError, ValueError, AttributeError) as exc:
            logger.warning("[memory.recall] 暂不可用 | 继续商品检索 | 类型=%s", type(exc).__name__)
            return []
