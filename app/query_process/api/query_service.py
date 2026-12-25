"""查询 API 核心：请求校验、后台主图执行、SSE 进度与 MongoDB 历史存档。"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass, field
from functools import partial
import json
import os
from pathlib import Path
import time
import traceback
from typing import Annotated, AsyncIterator, Awaitable, Callable
from uuid import UUID, uuid4

from fastapi import APIRouter, FastAPI, Header, HTTPException, Path as APIPath, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from kb.history import HistoryUnavailable, MongoHistoryStore
from kb.web.answer_payload import normalize_image_urls
from utils.image_url_utils import refresh_minio_image_urls
from kb.web.dialogue_payload import normalize_dialogue_summary
from state import WorkflowState
from workflow_logging import _run_id, log_async_step, logger
from app.query_process.tuning import use_query_profile
from app.query_process.manual_metrics import observe


PAGE = Path(__file__).resolve().parents[3] / "kb" / "web" / "query.html"
router = APIRouter()
Emit = Callable[[str, dict], Awaitable[None]]
Runner = Callable[..., Awaitable[dict]]
_MAX_EVENT_BYTES = 64 * 1024
_MAX_BUFFER_BYTES = 1024 * 1024
_FINAL_RESERVE_BYTES = 4096
_SESSION_ID_PATTERN = r"^[A-Za-z0-9_-]{1,128}$"


_PREVIEWS = {"p26": "p26-subject", "p27": "p27-manual", "p32": "p32-combined"}


def preview_available(service, version="p26"):
    memory = getattr(service, "memory", None)
    return (version in _PREVIEWS and os.getenv(f"ZG_{version.upper()}_PREVIEW") == "1"
            and service.execution_mode == "live"
            and getattr(memory, "local", False) is True)


def session_profile(service, sid):
    version, _, suffix = sid.partition("_")
    if preview_available(service, version):
        try:
            if str(UUID(suffix)) == suffix:
                return _PREVIEWS[version]
        except ValueError:
            pass
    return None

SessionId = Annotated[str, APIPath(min_length=1, max_length=128,
                                  pattern=_SESSION_ID_PATTERN, description="会话ID")]


class QueryRequest(BaseModel):
    """查询请求数据结构；会话历史由服务端维护。"""
    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., description="查询内容", min_length=1, max_length=4000,
                       strict=True, validation_alias=AliasChoices("query", "question"))
    session_id: str | None = Field(default=None, description="会话ID", min_length=1,
                                  max_length=128, pattern=_SESSION_ID_PATTERN, strict=True)
    is_stream: bool = Field(default=False, description="是否流式返回", strict=True,
                            validation_alias=AliasChoices("is_stream", "stream"))

    @field_validator("query", mode="before")
    @classmethod
    def strip_query(cls, value):
        return value.strip() if isinstance(value, str) else value


@log_async_step
async def run_query_graph(state: WorkflowState, emit: Emit, *,
                          stream: bool = False, history_store=None) -> dict:
    """后台图执行入口；进度经 emit 推送，结果交任务层校验、存档并发布。"""
    from kb.web.query_runner import run_query_graph as execute_query_graph

    logger.info("[api.run_query_graph] 执行主图 | 流式=%s | 历史条数=%d",
                stream, len(state.get("chat_history", [])))
    result = await execute_query_graph(state, emit, stream=stream, history_store=history_store)
    logger.info("[api.run_query_graph] 主图返回 | 状态=%s | 已完成节点数=%d",
                result.get("status"), len(result.get("done_list", [])))
    return result


@dataclass
class _Query:
    query_id: str
    stream: bool
    events: list[tuple[int, str]] = field(default_factory=list)
    buffered_bytes: int = 0
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task | None = None
    final: dict | None = None
    subscribers: int = 0
    started: float = field(default_factory=time.monotonic)
    history_persisted: bool = False
    pending_final: dict | None = None
    done_list: list[str] = field(default_factory=list)
    running_list: list[str] = field(default_factory=list)
    sealing: bool = False


@dataclass
class _Session:
    history: list[dict] = field(default_factory=list)
    queries: OrderedDict[str, _Query] = field(default_factory=OrderedDict)
    active: str | None = None
    touched: float = field(default_factory=time.monotonic)


class _EventBufferFull(RuntimeError):
    pass


class _Subscription:
    """持有预留配额的迭代器；未读取首帧也能显式释放，重复关闭安全。"""

    def __init__(self, iterator: AsyncIterator[str], session: _Session, query: _Query):
        self._iterator = iterator
        self._session = session
        self._query = query
        self._closed = False

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if self._closed:
            raise StopAsyncIteration
        try:
            return await self._iterator.__anext__()
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        # 先同步释放配额，再关闭生成器；取消不会跳过配额回收。
        if self._closed:
            return
        self._closed = True
        self._query.subscribers -= 1
        self._session.touched = time.monotonic()
        logger.info("[query_service] SSE 订阅结束 | 任务=%s | 连接数=%d",
                    self._query.query_id, self._query.subscribers)
        await self._iterator.aclose()


class _SubscriptionResponse(StreamingResponse):
    """HTTP 头或正文发送失败时，仍显式释放订阅配额。"""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()


class QueryService:
    """有界内存任务管理器；部署为单 worker，关闭时取消并等待后台任务。"""

    def __init__(self, runner: Runner | None = None, *, history_store=None, timeout_seconds: float = 120,
                 max_sessions: int = 128, ttl_seconds: float = 3600,
                 max_events: int = 512, execution_mode: str | None = None):
        if timeout_seconds <= 0 or ttl_seconds <= 0 or max_sessions < 1 or max_events < 2:
            raise ValueError("检索任务配置必须为正值，max_events 至少为 2")
        self.runner = runner
        self.history_store = history_store if history_store is not None else MongoHistoryStore()
        mode = os.getenv("QUERY_EXECUTION_MODE", "live") if execution_mode is None else execution_mode
        if not isinstance(mode, str) or mode not in {"live", "stub"}:
            raise ValueError("QUERY_EXECUTION_MODE 只允许 live 或 stub")
        self.execution_mode = mode
        self.timeout_seconds = timeout_seconds
        self.max_sessions = max_sessions
        self.ttl_seconds = ttl_seconds
        self.max_events = max_events
        self._sessions: dict[str, _Session] = {}
        self._tasks: set[asyncio.Task] = set()
        self._reservations: set[str] = set()
        self._operations: set[asyncio.Task] = set()
        self._closed = False

    def _prune(self) -> None:
        """按需清理已过期且没有任务或订阅者的会话，不驱逐活跃任务。"""
        now = time.monotonic()
        expired = [sid for sid, session in self._sessions.items()
                   if sid not in self._reservations and not session.active and now - session.touched > self.ttl_seconds
                   and not any(query.subscribers for query in session.queries.values())]
        for sid in expired:
            del self._sessions[sid]
        if expired:
            logger.info("[query_service] 清理过期会话 | 数量=%d", len(expired))

    def _reserve(self, sid: str) -> None:
        """在任何数据库 await 前预留会话，避免提交与清空互相穿插。"""
        if self._closed:
            raise HTTPException(503, "检索服务正在关闭")
        session = self._sessions.get(sid)
        if sid in self._reservations or (session and session.active):
            raise HTTPException(409, "该会话仍有任务或历史操作正在执行")
        self._reservations.add(sid)
        task = asyncio.current_task()
        if task:
            self._operations.add(task)

    def _release_reservation(self, sid: str) -> None:
        self._reservations.discard(sid)
        task = asyncio.current_task()
        if task:
            self._operations.discard(task)

    @staticmethod
    def _log_failure(error: BaseException, operation: str) -> None:
        frames = traceback.extract_tb(error.__traceback__)
        locations = " -> ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
        logger.error("[query_service:%s] 失败 | 类型=%s | 位置=%s", operation, type(error).__name__, locations)

    async def submit(self, payload: QueryRequest, *, scope=None) -> dict:
        """登记独立任务并立即返回；同会话串行，不阻塞其他会话。"""
        if self._closed:
            raise HTTPException(503, "检索服务正在关闭")
        self._prune()
        sid = str(payload.session_id or uuid4())
        profile = session_profile(self, sid)
        if sid.lower().startswith(("p27_", "p32_")) and not profile:
            raise HTTPException(404, "试用未开启或会话标识无效")
        memory = getattr(self, "memory", None)
        if memory:
            if not scope:
                raise HTTPException(401, "客户身份无效")
            if (profile == "p32-combined") != (scope == getattr(memory, "p32_scope", None)):
                raise HTTPException(404, "会话不存在")
            await memory.authorize(scope, sid, create=True)
        self._reserve(sid)
        created = False
        try:
            session = self._sessions.get(sid)
            if session is None:
                if len(self._sessions) >= self.max_sessions:
                    raise HTTPException(503, "会话数量达到上限，请稍后重试")
                session = self._sessions[sid] = _Session()
                created = True
            query_id = str(uuid4())
            configured = self.history_store.configured
            dialogue_state = {}
            if self.execution_mode == "live" and not configured:
                raise HTTPException(503, "真实查询需要配置历史数据库以恢复会话状态")
            if configured:
                try:
                    history = await self.history_store.load_history(sid, limit=20)
                    prior_history = [{"role": item["role"],
                                      "content": item.get("text", item.get("content", ""))}
                                     for item in history if item.get("role") in {"user", "assistant", "system"}]
                    if self.execution_mode == "live":
                        dialogue_state = await self.history_store.load_dialogue_state(sid)
                        if not isinstance(dialogue_state, dict):
                            raise ValueError("历史对话快照格式无效")
                    if memory:
                        # 读取上轮推荐序号和失效过滤都先于 _run，必须与本轮主图同档。
                        with use_query_profile(profile) if profile else nullcontext():
                            prior_history, dialogue_state = await asyncio.to_thread(
                                memory.store.model_history, scope, history, dialogue_state)
                    elif dialogue_state.get("version") == 2:
                        if (dialogue_state.get("pending") or {}).get("pending_type") == "memory":
                            dialogue_state["pending"] = None
                        elif dialogue_state.get("pending"):
                            dialogue_state["pending"].pop("pending_type", None)
                        dialogue_state["version"] = 1
                    await self.history_store.append_user(sid, query_id, payload.query)
                except Exception as error:
                    self._log_failure(error, "submit_history")
                    raise HTTPException(503, "历史数据库暂不可用，任务尚未启动") from None
            else:
                prior_history = deepcopy(session.history)
                logger.warning("[query_service] MongoDB 未配置，仅允许占位流程联调 | 历史未持久化")
            if self._closed:
                raise HTTPException(503, "检索服务正在关闭")
            # 保留上一轮及本轮，旧订阅持有原任务引用，不会读到下一轮事件。
            while len(session.queries) >= 2:
                session.queries.popitem(last=False)
            query = _Query(query_id=query_id, stream=payload.is_stream, history_persisted=configured)
            session.history = (deepcopy(prior_history) + [{"role": "user", "content": payload.query}])[-20:]
            session.queries[query_id] = query
            session.active = query_id
            session.touched = time.monotonic()
            state = WorkflowState(task_id=query_id, session_id=sid,
                                  original_question=payload.query,
                                  chat_history=deepcopy(prior_history), query_execution_mode=self.execution_mode)
            if self.execution_mode == "live":
                state["dialogue_state"] = deepcopy(dialogue_state)
                if memory:
                    state["memory_scope"] = scope
            query.task = asyncio.create_task(self._run(sid, session, query, state),
                                             name=f"query-{query_id}")
            self._tasks.add(query.task)
            query.task.add_done_callback(self._tasks.discard)
            logger.info("[query_service] 任务已接收 | 会话=%s | 任务=%s | 流式=%s | 历史条数=%d",
                        sid, query_id, payload.is_stream, len(prior_history))
            return {"session_id": sid, "query_id": query_id, "status": "accepted",
                    "stream": payload.is_stream, "is_stream": payload.is_stream, "mode": self.execution_mode,
                    "message": "结果正在处理中...", "history_persisted": configured}
        except BaseException:
            if created and not self._sessions[sid].queries:
                del self._sessions[sid]
            raise
        finally:
            self._release_reservation(sid)

    async def wait_result(self, session_id: str, query_id: str) -> dict:
        """非流式等待终态；HTTP 请求断开不会取消独立后台任务。"""
        query = self._sessions[session_id].queries[query_id]
        if query.task:
            try:
                await asyncio.shield(query.task)
            except asyncio.CancelledError:
                if not query.task.done() or query.final is None:
                    raise
        return deepcopy(query.final)

    @staticmethod
    def _encode(query: _Query, event: str, data: dict, seq: int) -> str:
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return f"id: {query.query_id}:{seq}\nevent: {event}\ndata: {body}\n\n"

    async def _emit(self, sid: str, query: _Query, event: str, data: dict) -> None:
        if event not in {"progress", "delta", "final"} or not isinstance(data, dict):
            raise ValueError("检索事件格式不正确")
        if query.final is not None or query.sealing or (event == "delta" and not query.stream):
            return
        if event == "final":
            # 先保留 runner 的终态，等 MongoDB 收尾成功后才能推送。
            if query.pending_final is None:
                query.pending_final = deepcopy(data)
            return
        if event == "progress":
            data = deepcopy(data)
            node = data.get("node")
            # 子题完成不是父执行节点完成；父进度由图的生命周期单独更新。
            if isinstance(node, str) and not data.get("subquery_id"):
                if data.get("status") in {"done", "completed", "complete", "skipped"}:
                    if node not in query.done_list:
                        query.done_list.append(node)
                    if node in query.running_list:
                        query.running_list.remove(node)
                elif data.get("status") == "running" and node not in query.running_list:
                    query.running_list.append(node)
            if isinstance(data.get("done_list"), list):
                query.done_list = deepcopy(data["done_list"])
            if isinstance(data.get("running_list"), list):
                query.running_list = deepcopy(data["running_list"])
            data.update(done_list=deepcopy(query.done_list), running_list=deepcopy(query.running_list))
        async with query.condition:
            seq = len(query.events) + 1
            encoded = self._encode(query, event, {**deepcopy(data), "session_id": sid,
                                                  "query_id": query.query_id}, seq)
            size = len(encoded.encode("utf-8"))
            if (len(query.events) >= self.max_events - 2 or size > _MAX_EVENT_BYTES
                    or query.buffered_bytes + size > _MAX_BUFFER_BYTES - _FINAL_RESERVE_BYTES):
                raise _EventBufferFull("event limit")
            query.events.append((seq, encoded))
            query.buffered_bytes += size
            query.condition.notify_all()
        logger.debug("[query_service] 事件已缓冲 | 任务=%s | 类型=%s | 序号=%d",
                     query.query_id, event, seq)

    def _terminal_frames(self, query: _Query, payload: dict) -> list[tuple[int, str]]:
        """用最终相同的帧编码同时服务容量预检和发布，避免估算不一致。"""
        frames = []
        seq = len(query.events) + 1
        if payload["status"] == "failed":
            error_data = {key: payload[key] for key in ("session_id", "query_id", "status", "message")}
            error_data["message"] = str(error_data["message"])[:500]
            error_data["error"] = error_data["message"]
            error_data["error_code"] = payload.get("error_code", "QUERY_FAILED")
            frames.append((seq, self._encode(query, "error", error_data, seq)))
            seq += 1
        frames.append((seq, self._encode(query, "final", payload, seq)))
        return frames

    def _prepare_final(self, sid: str, query: _Query, result: dict) -> dict:
        """持久化前校验并形成真正可发布的终态，容量包含所有补齐字段。"""
        if not isinstance(result, dict):
            raise ValueError("检索最终结果必须为字典")
        payload = deepcopy(result)
        payload.pop("_history", None)
        payload.pop("dialogue_state", None)
        if "dialogue_summary" in payload:
            payload["dialogue_summary"] = normalize_dialogue_summary(payload["dialogue_summary"])
        status = payload.get("status")
        if status not in {"stub", "completed", "needs_clarification", "failed"}:
            raise ValueError("检索最终状态不正确")
        payload.setdefault("answer", "")
        payload.setdefault("citations", [])
        images = refresh_minio_image_urls(normalize_image_urls(payload.get("image_urls", payload.get("images", []))))
        payload.update(image_urls=images, images=deepcopy(images))
        payload["history_assistant_saved"] = payload.get("history_assistant_saved") is True
        payload.setdefault("done_list", deepcopy(query.done_list))
        payload.setdefault("message", "查询流程验证完成" if status == "stub" else
                           "请补充信息" if status == "needs_clarification" else
                           "查询失败" if status == "failed" else "查询完成")
        if status == "stub":
            payload.setdefault("stub_message", payload["message"])
        if status != "failed":
            payload["message"] = "处理完成！"
        payload.update(session_id=sid, query_id=query.query_id,
                       mode=self.execution_mode,
                       history_persisted=query.history_persisted)
        if not isinstance(payload["answer"], str):
            raise ValueError("检索答案必须为文本")
        # false 比 true 多一个字节，预检保守包含持久化标记变化。
        measured = {**payload, "history_persisted": False, "history_assistant_saved": False}
        frames = self._terminal_frames(query, measured)
        sizes = [len(frame.encode("utf-8")) for _, frame in frames]
        if (any(size > _MAX_EVENT_BYTES for size in sizes)
                or query.buffered_bytes + sum(sizes) > _MAX_BUFFER_BYTES
                or len(query.events) + len(frames) > self.max_events):
            payload = self._failed("EVENT_BUFFER_LIMIT", "结果超过事件缓冲上限，请缩小问题范围后重试")
            payload.update(session_id=sid, query_id=query.query_id, mode=self.execution_mode,
                           done_list=[], history_persisted=query.history_persisted)
            logger.warning("[query_service] 终态容量预检失败 | 任务=%s", query.query_id)
        return payload

    async def _finish(self, sid: str, query: _Query, result: dict, *, prepared: bool = False) -> None:
        """仅发布已校验终态；普通失败调用仍先走同一标准化过程。"""
        async with query.condition:
            if query.final is not None:
                return
            query.sealing = True
            payload = deepcopy(result) if prepared else self._prepare_final(sid, query, result)
            frames = self._terminal_frames(query, payload)
            query.final = payload
            query.events.extend(frames)
            query.buffered_bytes += sum(len(frame.encode("utf-8")) for _, frame in frames)
            query.condition.notify_all()
        logger.info("[query_service] 最终事件已就绪 | 任务=%s | 状态=%s | 事件数=%d | 耗时=%.2fs",
                    query.query_id, payload["status"], len(query.events), time.monotonic() - query.started)

    async def _commit_final(self, sid: str, query: _Query, metadata: dict, payload: dict) -> None:
        """完成存档与终态发布构成延迟取消区间，成功落库后保留相同终态。"""
        async def commit():
            if query.history_persisted:
                try:
                    await self.history_store.complete_turn(sid, query.query_id, metadata, deepcopy(payload))
                    if payload["status"] in {"completed", "needs_clarification"} and payload.get("answer"):
                        payload["history_assistant_saved"] = True
                except Exception as error:
                    query.history_persisted = False
                    self._log_failure(error, "complete_history")
                    raise HistoryUnavailable("历史数据库暂不可用") from None
            await self._finish(sid, query, payload, prepared=True)
            if getattr(self, "memory", None):
                self.memory.worker.wake.set()

        task = asyncio.create_task(commit())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            task.result()  # 真正写失败则向上传播，不能发布成功；成功则保留已发布结果。
            logger.info("[query_service] 取消延迟至存档和终态发布完成 | 任务=%s", query.query_id)

    @staticmethod
    def _failed(code: str, message: str) -> dict:
        return {"answer": "", "citations": [], "images": [], "image_urls": [],
                "history_assistant_saved": False, "status": "failed",
                "error_code": code, "message": message, "mode": "stub"}

    async def _run(self, sid: str, session: _Session, query: _Query, state: WorkflowState) -> None:
        token = _run_id.set(query.query_id)
        logger.info("[query_service] 后台任务开始 | 任务=%s", query.query_id)
        try:
            runner = self.runner
            if runner is None:
                runner = partial(run_query_graph, history_store=self.history_store)

            async def emit(event: str, data: dict):
                await self._emit(sid, query, event, data)

            profile = session_profile(self, sid)
            if profile:
                logger.info("[query_service] 本机试用 | 配置=%s", profile)
            effective = profile or os.getenv("RAG_QUERY_PROFILE") or "baseline"
            monitor = observe(effective) if profile == "p32-combined" or preview_available(self, "p27") else nullcontext()
            with monitor, (use_query_profile(profile) if profile else nullcontext()):
                result = await asyncio.wait_for(runner(deepcopy(state), emit, stream=query.stream),
                                                timeout=self.timeout_seconds)
            # 聚合返回值保留历史元数据和节点进度；仅兼容只推送final、不返回字典的旧runner。
            result = deepcopy(result if isinstance(result, dict) else query.pending_final)
            if not isinstance(result, dict):
                raise ValueError("检索最终结果必须为字典")
            metadata = result.pop("_history", {})
            if not isinstance(metadata, dict):
                raise ValueError("历史元数据必须为字典")
            query.sealing = True
            prepared = self._prepare_final(sid, query, result)
            await self._commit_final(sid, query, metadata, prepared)
        except asyncio.CancelledError:
            await self._finish(sid, query, self._failed("SERVICE_STOPPED", "服务正在关闭，请重新提交"))
            logger.warning("[query_service] 后台任务已取消 | 任务=%s", query.query_id)
            raise
        except Exception as error:
            code = ("QUERY_TIMEOUT" if isinstance(error, TimeoutError) else
                    "HISTORY_UNAVAILABLE" if isinstance(error, HistoryUnavailable) else
                    "EVENT_BUFFER_LIMIT" if isinstance(error, _EventBufferFull) else "QUERY_FAILED")
            if code == "HISTORY_UNAVAILABLE":
                query.history_persisted = False
            message = {"QUERY_TIMEOUT": "查询超时，请稍后重试",
                       "EVENT_BUFFER_LIMIT": "结果超过事件缓冲上限，请缩小问题范围后重试",
                       "HISTORY_UNAVAILABLE": "历史数据库暂不可用，本轮未确认完成，请稍后重试",
                       "QUERY_FAILED": "查询执行失败，请查看服务端日志"}[code]
            self._log_failure(error, "run")
            await self._finish(sid, query, self._failed(code, message))
        finally:
            if query.final and query.final["status"] in {"completed", "needs_clarification"}:
                answer = query.final.get("answer", "")
                if answer:
                    session.history = (session.history + [{"role": "assistant", "content": answer[:16000]}])[-20:]
            if session.active == query.query_id:
                session.active = None
            session.touched = time.monotonic()
            logger.info("[query_service] 后台任务结束 | 任务=%s | 耗时=%.2fs",
                        query.query_id, time.monotonic() - query.started)
            _run_id.reset(token)

    def can_replay(self, session_id: str, query_id: str) -> bool:
        """只探测当前会话尚可回放的流式任务，不分配订阅或延长有效期。"""
        self._prune()
        session = self._sessions.get(session_id)
        query = session.queries.get(query_id) if session else None
        return bool(query and query.stream)

    def subscribe(self, session_id: str, query_id: str | None = None,
                  last_event_id: str | None = None) -> AsyncIterator[str]:
        """先验证会话/任务/游标与订阅配额，再返回独立回放迭代器。"""
        self._prune()
        session = self._sessions.get(session_id)
        if not session or not session.queries:
            raise HTTPException(404, "会话不存在或已过期")
        query_id = query_id or next(reversed(session.queries))
        query = session.queries.get(query_id)
        if query is None:
            raise HTTPException(404, "任务不存在或已过期")
        cursor = 0
        if last_event_id:
            prefix, separator, raw_seq = last_event_id.rpartition(":")
            if (not separator or prefix != query_id or not raw_seq.isascii() or not raw_seq.isdigit()
                    or len(raw_seq) > 10):
                raise HTTPException(400, "事件游标不属于当前任务或格式不正确")
            cursor = int(raw_seq)
            if cursor > len(query.events):
                raise HTTPException(400, "事件游标超过当前任务进度")
        if query.subscribers >= 4:
            raise HTTPException(429, "当前任务的连接数达到上限")
        query.subscribers += 1
        session.touched = time.monotonic()
        logger.info("[query_service] SSE 订阅建立 | 任务=%s | 回放起点=%d | 连接数=%d",
                    query_id, cursor, query.subscribers)
        return _Subscription(self._events(session_id, query, cursor), session, query)

    async def _events(self, sid: str, query: _Query, cursor: int) -> AsyncIterator[str]:
        ready = json.dumps({"session_id": sid, "query_id": query.query_id, "mode": self.execution_mode},
                           ensure_ascii=False, separators=(",", ":"))
        yield f"event: ready\ndata: {ready}\n\n"
        while True:
            heartbeat = False
            async with query.condition:
                if cursor == len(query.events) and query.final is None:
                    try:
                        await asyncio.wait_for(query.condition.wait(), timeout=15)
                    except TimeoutError:
                        heartbeat = True
                events = query.events[cursor:]
                finished = query.final is not None
            if heartbeat:
                logger.info("[query_service] 查询仍在执行，等待新事件 | 任务=%s | 已等待=%.2fs",
                            query.query_id, time.monotonic() - query.started)
                yield ": keep-alive\n\n"
            for seq, encoded in events:
                cursor = seq
                yield encoded
            if finished:
                return

    async def close(self) -> None:
        """关闭接收入口，取消并回收所有独立后台任务。"""
        self._closed = True
        current = asyncio.current_task()
        tasks = tuple(self._tasks | {task for task in self._operations if task is not current})
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        # create_task 后尚未获得执行机会就关闭时，协程内部 finally 不会运行。
        for sid, session in self._sessions.items():
            for query in session.queries.values():
                if query.final is None:
                    await self._finish(sid, query, self._failed("SERVICE_STOPPED", "服务正在关闭，请重新提交"))
            session.active = None
        await self.history_store.close()
        logger.info("[query_service] 服务已关闭 | 回收任务数=%d", len(tasks))

    async def get_history(self, session_id: str, limit: int = 50) -> dict:
        """从 MongoDB 读取会话历史，绝不把内存缓存伪装为已持久化记录。"""
        if self._closed:
            raise HTTPException(503, "检索服务正在关闭")
        if not self.history_store.configured:
            raise HTTPException(503, "历史数据库尚未配置")
        if not 1 <= limit <= 200:
            raise HTTPException(422, "历史条数必须为 1 到 200")
        operation = asyncio.current_task()
        if operation:
            self._operations.add(operation)
        try:
            records = await self.history_store.load_history(session_id, limit=limit)
        except Exception as error:
            self._log_failure(error, "read_history")
            raise HTTPException(503, "历史数据库暂不可用") from None
        finally:
            if operation:
                self._operations.discard(operation)
        records = deepcopy(records)
        for record in records:
            if "image_urls" in record or "images" in record:
                images = refresh_minio_image_urls(normalize_image_urls(record.get("image_urls", record.get("images", []))))
                record.update(image_urls=images, images=deepcopy(images))
        logger.info("[query_service] 历史接口读取完成 | 会话=%s | 条数=%d", session_id, len(records))
        return {"session_id": session_id, "items": deepcopy(records),
                "history": deepcopy(records), "history_persisted": True}

    async def clear_history(self, session_id: str) -> dict:
        """原子预留会话后删除 MongoDB 历史，成功后清理本地会话缓存。"""
        self._reserve(session_id)
        try:
            if not self.history_store.configured:
                raise HTTPException(503, "历史数据库尚未配置")
            try:
                deleted = await self.history_store.clear_session(session_id)
            except Exception as error:
                self._log_failure(error, "clear_history")
                raise HTTPException(503, "历史数据库暂不可用") from None
            self._sessions.pop(session_id, None)
            logger.info("[query_service] 历史接口清空完成 | 会话=%s | 删除条数=%d", session_id, deleted)
            return {"session_id": session_id, "deleted_count": deleted,
                    "message": "History cleared", "history_persisted": True}
        finally:
            self._release_reservation(session_id)


@router.get("/query.html")
@router.get("/chat.html")
def get_query_page() -> FileResponse:
    """返回与查询 API 同源的对话页面。"""
    if not PAGE.is_file():
        raise HTTPException(404, "查询页面不存在")
    logger.info("[get_query_page] 返回查询页面")
    return FileResponse(PAGE, media_type="text/html", headers={"Cache-Control": "no-cache"})


@router.get("/p26.html",include_in_schema=False)
@router.get("/p27.html",include_in_schema=False)
@router.get("/p32.html",include_in_schema=False)
def preview_page(request: Request):
    service = request.app.state.query_service
    version = Path(request.url.path).stem
    if not preview_available(service, version):
        raise HTTPException(404, "本机试用未开启")
    service.memory.principal(request)
    response = get_query_page()
    if version == "p32" and os.getenv("ZG_P32_TRIAL_RUN"):
        # 仅向一次性验收客户端证明本机进程的批次，避免向正式试用空间提交测试对话。
        from hashlib import sha256
        response.headers["X-ZG-Check"] = sha256(service.memory.p32_scope.encode()).hexdigest()
    return response


@router.post("/query")
async def post_query(payload: QueryRequest, request: Request):
    """流式提交立即 202；非流式等待完整终态后返回结果。"""
    service = request.app.state.query_service
    logger.info("[post_query] 接收查询 | 流式=%s | 提供会话=%s", payload.is_stream, payload.session_id is not None)
    memory = getattr(service, "memory", None)
    from app.customer_memory.api import session_scope
    accepted = (await service.submit(payload, scope=session_scope(request, payload.session_id))
                if memory else await service.submit(payload))
    if payload.is_stream:
        logger.info("[post_query] 分支=流式 | 后台任务已登记 | 等待SSE订阅")
        return JSONResponse(accepted, status_code=202)
    logger.info("[post_query] 分支=非流式 | 等待完整查询结果")
    result = await service.wait_result(accepted["session_id"], accepted["query_id"])
    status = 200
    if result["status"] == "failed":
        status = {"QUERY_TIMEOUT": 504, "HISTORY_UNAVAILABLE": 503,
                  "SERVICE_STOPPED": 503}.get(result.get("error_code"), 500)
    logger.info("[post_query] 非流式返回 | HTTP状态=%d | 结果状态=%s", status, result["status"])
    return JSONResponse(result, status_code=status)


@router.head("/stream/{session_id}")
async def probe_stream(session_id: SessionId, request: Request, query_id: UUID):
    """刷新恢复前按 SSE 相同的会话权限核验任务，不回传内容。"""
    from app.customer_memory.api import check_session
    await check_session(request, session_id)
    available = request.app.state.query_service.can_replay(session_id, str(query_id))
    logger.info("[probe_stream] 流式任务可回放=%s", available)
    return Response(status_code=204 if available else 404, headers={"Cache-Control": "no-store"})


@router.get("/stream/{session_id}")
async def stream_query(session_id: SessionId, request: Request, query_id: UUID | None = None,
                       last_event_id: str | None = Header(default=None, alias="Last-Event-ID")):
    """SSE 支持独立订阅、历史回放和 Last-Event-ID 断线续接。"""
    from app.customer_memory.api import check_session
    await check_session(request, session_id)
    events = request.app.state.query_service.subscribe(session_id,
              str(query_id) if query_id is not None else None, last_event_id)
    return _SubscriptionResponse(events, media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/history/{session_id}")
async def get_query_history(session_id: SessionId, request: Request, limit: int = Query(default=50, ge=1, le=200)):
    from app.customer_memory.api import check_session
    scope = await check_session(request, session_id)
    service = request.app.state.query_service
    data = await service.get_history(session_id, limit=limit)
    memory = getattr(service, "memory", None)
    # 鉴权得到的客户范围同时约束历史与引用，普通会话和试用会话共用同一恢复规则。
    if memory is not None and scope:
        try:
            refs = await asyncio.to_thread(memory.store.history_references, scope, session_id, data["items"])
        except Exception as exc:
            service._log_failure(exc, "history_references")
            raise HTTPException(503, "客户依据暂时无法读取") from None
        logger.info("[memory.history] 引用回读完成 | 回合=%d", len(refs))
        for key in ("items", "history"):
            for msg in data[key]:
                if msg["role"] == "assistant" and msg["query_id"] in refs:
                    msg["memory_refs"] = refs[msg["query_id"]]
    return data


@router.delete("/history/{session_id}")
async def delete_query_history(session_id: SessionId, request: Request):
    from app.customer_memory.api import check_session
    await check_session(request, session_id)
    return await request.app.state.query_service.clear_history(session_id)


@router.get("/health")
def query_health() -> dict:
    """只检查 Web 进程存活，不宣称数据库或真实检索节点就绪。"""
    return {"ok": True}


__all__ = [
    "FastAPI",
    "APIRouter",
    "HTTPException",
    "Request",
    "FileResponse",
    "JSONResponse",
    "StreamingResponse",
    "BaseModel",
    "Field",
    "HistoryUnavailable",
    "MongoHistoryStore",
    "WorkflowState",
    "logger",
    "PAGE",
    "Emit",
    "Runner",
    "SessionId",
    "QueryRequest",
    "QueryService",
    "router",
    "run_query_graph",
    "get_query_page",
    "post_query",
    "stream_query",
    "get_query_history",
    "delete_query_history",
    "query_health",
]
