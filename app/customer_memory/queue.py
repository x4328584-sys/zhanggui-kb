"""单机 MongoDB 可靠投递。业务文档带发件箱，任务可重复领取，副作用按源版本幂等。"""
import hashlib
from pathlib import Path
import time
import traceback
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from workflow_logging import logger


def identity(*parts):
    return hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()


def operation_label(job):
    operation = job.get("operation")
    return operation if operation in ("extract", "retain", "delete") else "unknown"


def error_location(error):
    frames = traceback.extract_tb(error.__traceback__, limit=-1)
    return f"{Path(frames[0].filename).name}:{frames[0].lineno}" if frames else "-"


def event(scope, operation, target, *, version=None):
    return {"_id": identity(scope, operation, target, version or ""),
            "scope": scope, "operation": operation, "target": target, "pending": True}


class Queue:
    def __init__(self, history):
        self.history = history
        db = history.database
        self.records = db.memory_records
        self.tasks = db.memory_tasks
        self.sessions = db.memory_sessions
        self.tasks.create_index([("status", 1), ("ready", 1)])
        self.records.create_index([("scope", 1), ("status", 1), ("created", -1)])
        self.records.create_index([("expires", 1), ("status", 1)])
        self.records.create_index([("scope", 1), ("sources", 1)])
        for collection in (history, self.records):
            collection.create_index("memory_outbox.pending", sparse=True)

    def enqueue(self, ticket):
        # 仅插入，投递器在写入与确认之间退出时，不得把已完成任务重新执行。
        data = {k: ticket[k] for k in ("_id", "operation", "target", "scope")}
        data.update(status="pending", attempts=0, ready=time.time())
        try:
            self.tasks.update_one({"_id": data["_id"]}, {"$setOnInsert": data}, upsert=True)
        except DuplicateKeyError:
            if not self.tasks.find_one({"_id": data["_id"]}, {"_id": 1}):
                raise

    def dispatch(self, limit=32):
        sent = 0
        for collection in (self.history, self.records):
            for row in collection.find({"memory_outbox.pending": True}, {"memory_outbox": 1}).limit(limit):
                ticket = row["memory_outbox"]
                self.enqueue(ticket)
                # 旧的 retain 不能确认此时刚生成的 delete。
                collection.update_one({"_id": row["_id"], "memory_outbox._id": ticket["_id"]},
                                      {"$set": {"memory_outbox.pending": False}})
                sent += 1
        if sent:
            logger.info("[memory.dispatch] 已投递=%d | 集合=memory_tasks", sent)
        return sent

    def claim(self, lease=180):
        now = time.time()
        return self.tasks.find_one_and_update(
            {"status": {"$in": ["pending", "running"]}, "ready": {"$lte": now}},
            {"$set": {"status": "running", "token": uuid4().hex, "ready": now + lease},
             "$inc": {"attempts": 1}}, sort=[("ready", 1)], return_document=ReturnDocument.AFTER)

    def finish(self, job, error=None, *, elapsed=None):
        state = {"status": "done", "ready": 0}
        if error is not None:
            state = {"status": "pending" if job["attempts"] < 8 else "failed",
                     "ready": time.time() + min(300, 2 ** job["attempts"]),
                     "error_type": type(error).__name__}
        matched = self.tasks.update_one(
            {"_id": job["_id"], "token": job["token"], "status": "running"},
            {"$set": state, "$unset": {"token": ""}}).matched_count
        # 仅记录本次领取实际写入的结果，过期回执不能宣告最终失败。
        if matched and error is not None:
            log = logger.error if state["status"] == "failed" else logger.warning
            log("[memory.task] 状态=%s | 操作=%s | 尝试=%d | 处理耗时=%s | 异常=%s | 位置=%s",
                state["status"], operation_label(job), job["attempts"],
                f"{elapsed:.2f}s" if elapsed is not None else "-", state["error_type"], error_location(error))
        return matched

    def retry_failed(self, scope):
        return self.tasks.update_many({"scope": scope, "status": "failed"},
                                      {"$set": {"status": "pending", "ready": time.time(), "attempts": 0},
                                       "$unset": {"error_type": ""}}).modified_count

    def compensate(self, scope, doc):
        # 用新事件号补删，即使旧 delete 已结束或正在执行也不会吞掉请求。
        self.records.update_one({"scope": scope, "_id": doc, "status": {"$ne": "active"}},
                                {"$set": {"memory_outbox": event(scope, "delete", doc, version=uuid4().hex)}})
