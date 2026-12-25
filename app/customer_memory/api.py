"""本机单客模式或服务端令牌映射。所有会话和记忆操作在数据库访问前限定客户。"""
import asyncio
from contextlib import nullcontext, suppress
import hashlib
import json
import os
import re

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .engine import Engine
from .queue import identity
from .store import Conflict, Store, alive
from .worker import Worker
from workflow_logging import logger
from app.query_process.tuning import use_query_profile


def preview_owner(run=""):
    """只由本机启动进程选择隔离空间。验收脚本使用一次性 UUID。"""
    if not run:
        return identity("local", "p32-preview")
    if not re.fullmatch("[0-9a-f]{32}", run):
        raise ValueError("验收批次无效")
    return identity("local", "p32-check", run)


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    fact_text: str = Field(min_length=2, max_length=120)


class Memory:
    def __init__(self, store):
        self.store = store
        self.engine = Engine()
        self.worker = Worker(store, self.engine)
        self.task = None
        self.users = json.loads(os.environ.get("ZG_MEMORY_USERS") or "{}")
        if not isinstance(self.users, dict) or not all(
                re.fullmatch("[a-f0-9]{64}", token) and isinstance(name, str)
                and re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", name)
                for token,name in self.users.items()):
            raise ValueError("客户令牌映射格式错误")
        self.local = not self.users and os.getenv("ZG_MEMORY_LOCAL_OWNER") == "1"
        self.p32_scope = (preview_owner(os.getenv("ZG_P32_TRIAL_RUN", ""))
                          if self.local and os.getenv("ZG_P32_PREVIEW") == "1" else None)
        if not self.users and not self.local:
            raise ValueError("未配置记忆身份，拒绝启动")

    def principal(self, request):
        if (not request.client or request.client.host not in {"127.0.0.1","::1"}
                or request.url.hostname not in {"127.0.0.1","localhost"}
                or request.headers.get("origin") not in {None, str(request.base_url).rstrip("/")}
                or request.headers.get("sec-fetch-site") in {"cross-site","same-site"}):
            raise HTTPException(403, "仅限本机同源请求")
        if self.local:
            return identity("local","owner")
        auth = request.headers.get("authorization","")
        name = self.users.get(hashlib.sha256(auth[7:].encode()).hexdigest()) if auth.startswith("Bearer ") else None
        if not name:
            raise HTTPException(401, "需要客户凭证")
        return identity("customer", name)

    async def authorize(self, scope, sid, create=False):
        if not await asyncio.to_thread(self.store.authorize_session, scope, sid,
                                       create=create, legacy=self.local and scope != self.p32_scope):
            raise HTTPException(404, "会话不存在")

    async def close(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        await self.engine.client.aclose()


async def start(service):
    if os.getenv("ZG_MEMORY_ENABLED") != "1" or service.execution_mode != "live":
        return
    history = service.history_store
    store = await asyncio.to_thread(lambda: Store(history._get_collection()))
    history.memory = service.memory = Memory(store)
    service.memory.task = asyncio.create_task(service.memory.worker.run(), name="zg-memory-worker")
    logger.info("[memory] 客户记忆已启动 | 身份模式=%s", "本机" if service.memory.local else "令牌")


def _preview_scope(service):
    from app.query_process.api.query_service import preview_available
    if not preview_available(service, "p32") or not service.memory.p32_scope:
        raise HTTPException(404, "P32 试用未开启")
    return service.memory.p32_scope


def session_scope(request, sid):
    from app.query_process.api.query_service import session_profile
    service = request.app.state.query_service
    memory = getattr(service, "memory", None)
    principal = memory.principal(request) if memory else None
    if sid and sid.lower().startswith("p32_"):
        if session_profile(service, sid) != "p32-combined":
            raise HTTPException(404, "P32 试用未开启或会话标识无效")
        return _preview_scope(service)
    return principal


async def check_session(request, sid):
    memory = getattr(request.app.state.query_service, "memory", None)
    scope = session_scope(request, sid)
    if memory:
        await memory.authorize(scope, sid)
    return scope


def current(request):
    memory = getattr(request.app.state.query_service, "memory", None)
    if not memory:
        raise HTTPException(404, "客户记忆未启用")
    scope = memory.principal(request)
    if request.scope["path"].startswith("/p32/"):
        scope = _preview_scope(request.app.state.query_service)
    return memory, scope


router = APIRouter(prefix="/memories")


@router.get("")
async def memories(request: Request, keyword: str=Query("",max_length=60),
                   page: int=Query(1,ge=1,le=10000), size: int=Query(20,ge=1,le=50)):
    memory, scope = current(request)
    def read():
        query = alive(scope)
        if keyword:
            query["fact_text"] = {"$regex":re.escape(keyword), "$options":"i"}
        store = memory.store
        # 先读发件箱，再统计已派发任务，最后取事实。按投递方向观察，避免
        # pending -> running 或发件箱 -> 任务交接期间两处都被读成空。
        outbox = {"memory_outbox.scope":scope, "memory_outbox.pending":True}
        waiting = store.history.count_documents(outbox)
        busy = {"scope":scope, "status":{"$in":["pending","running","failed"]}}
        stats = {"pending":0, "running":0, "failed":0}
        for row in store.tasks.aggregate([{"$match":busy},{"$group":{"_id":"$status","n":{"$sum":1}}}]):
            stats[row["_id"]] = row["n"]
        waiting += store.records.count_documents(outbox)
        if not waiting and not any(stats.values()):
            # 提取结束后可能立即派生 retain/delete，再确认没有已派发的子任务。
            if job := store.tasks.find_one(busy,{"status":1}):
                stats[job["status"]] = store.tasks.count_documents({"scope":scope,"status":job["status"]}) or 1
        rows = store.records.find(query).sort([("created",-1), ("_id",-1)]).skip((page-1)*size).limit(size)
        result = [{"document_id":r["_id"], **{k:r[k] for k in ("fact_text", "category", "created","expires","source")}}
                  for r in rows]
        return {"items":result, "total":store.records.count_documents(query), "waiting":waiting, **stats}
    return await asyncio.to_thread(read)


@router.get("/{document_id}/source")
async def source(request: Request, document_id: str):
    memory, scope = current(request)
    def read():
        rows = memory.store.active(scope, [document_id])
        if rows:
            qid = rows[0]["source"]
            answer = memory.store.history.find_one({"memory_scope":scope, "query_id":qid, "role":"assistant"})
            if answer:
                user = memory.store.history.find_one({"session_id":answer["session_id"], "query_id":qid,"role":"user"})
                if user:
                    return {"text": user["text"], "session_id":user["session_id"]}
        raise HTTPException(404, "原记录已清除或来自手工编辑")
    return await asyncio.to_thread(read)


@router.patch("/{document_id}")
async def change(request: Request, document_id: str, body: Edit):
    memory, scope = current(request)
    try:
        with use_query_profile("p32-combined") if scope == memory.p32_scope else nullcontext():
            new = await asyncio.to_thread(memory.store.edit, scope, document_id, body.fact_text)
    except Conflict:
        raise HTTPException(409, "记录已变更") from None
    except ValueError:
        raise HTTPException(422, "内容须为同类别的单条客户自述") from None
    memory.worker.wake.set()
    return {"document_id":new["_id"]}


@router.delete("/{document_id}")
async def forget(request: Request, document_id: str):
    memory, scope = current(request)
    try:
        await asyncio.to_thread(memory.store.retire, scope, document_id)
    except Conflict:
        raise HTTPException(409, "记录已变更") from None
    memory.worker.wake.set()
    return {"status":"forgotten", "sync":"pending"}


@router.post("/retry")
async def retry(request: Request):
    memory, scope = current(request)
    count = await asyncio.to_thread(memory.store.retry_failed, scope)
    memory.worker.wake.set()
    return {"count":count}
