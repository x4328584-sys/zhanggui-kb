"""仅连接本机隔离测试库。用真实 Mongo 验证各个进程中断边界。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
import pymongo
from app.customer_memory.queue import Queue
from kb.history import MongoHistoryStore


async def run():
    db = "zg_test_" + uuid4().hex
    uri = "mongodb://127.0.0.1:27189"
    client = pymongo.MongoClient(uri, serverSelectionTimeoutMS=2000)
    store = MongoHistoryStore(uri, db, "history")
    try:
        await store.append_user("sid", "qid", "我家有猫")
        async def save():
            await store.complete_turn("sid", "qid", {"memory": {"scope": "A", "extract": True}},
                                      {"status": "completed", "answer": "好的"})
        await save()
        history = client[db].history
        ticket = history.find_one({"role": "assistant"})["memory_outbox"]
        assert ticket["pending"] and ticket["target"] == "qid"
        await store.close()
        store = MongoHistoryStore(uri, db, "history")
        Queue(history).enqueue(ticket)  # 模拟副本已入队、确认尚未写回时进程退出
        queue = Queue(history)
        assert queue.dispatch() == 1
        await save()
        assert queue.dispatch() == 0 and queue.tasks.count_documents({}) == 1
        with ThreadPoolExecutor(10) as pool:
            jobs = list(filter(bool, pool.map(lambda _: queue.claim(), range(10))))
        assert len(jobs) == 1
        queue.tasks.update_one({}, {"$set": {"ready": 0}})
        recovered = Queue(history).claim()
        assert recovered["attempts"] == 2 and not queue.finish(jobs[0])
        assert queue.finish(recovered)
        queue.enqueue(ticket)
        assert not queue.claim()
        print("PASS atomic outbox, redelivery, 10 concurrent claims, expired lease and stale ACK")
    finally:
        await store.close()
        client.drop_database(db)
        client.close()


if __name__ == "__main__":
    asyncio.run(run())
