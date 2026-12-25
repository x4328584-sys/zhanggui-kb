"""通用 MongoDB 会话历史工具：kb002 六字段存储，可由节点与 Web 共同调用。"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from copy import deepcopy
import os
from pathlib import Path
from threading import Lock
import time
from uuid import uuid4

from langchain_core.messages import BaseMessage

from workflow_logging import log_async_step, logger


class HistoryUnavailable(RuntimeError):
    """对外统一表示历史存储未配置或暂不可用。"""


class MongoHistoryStore:
    """同步 PyMongo 操作在线程池执行；首次需要历史时才连接与建索引。"""

    def __init__(self, uri: str | None = None, database: str | None = None,
                 collection: str | None = None, *, timeout_ms: int = 3000):
        if uri is None:
            from dotenv import load_dotenv
            load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
        self._uri = uri if uri is not None else os.getenv("MONGODB_URI", "")
        self._database = database if database is not None else os.getenv("MONGODB_DATABASE", "zhanggui")
        self._collection_name = collection if collection is not None else os.getenv("MONGODB_COLLECTION", "kb002")
        if (not isinstance(self._uri, str) or not isinstance(self._database, str)
                or not self._database.strip() or not isinstance(self._collection_name, str)
                or not self._collection_name.strip() or "\x00" in self._database + self._collection_name
                or isinstance(timeout_ms, bool) or not isinstance(timeout_ms, int) or timeout_ms <= 0):
            raise ValueError("历史数据库配置类型或取值不正确")
        self._timeout_ms = timeout_ms
        self._client = None
        self._collection = None
        self._lock = Lock()
        self._closed = False

    @property
    def configured(self) -> bool:
        return bool(self._uri.strip())

    def _get_collection(self):
        if not self.configured:
            raise HistoryUnavailable("历史数据库尚未配置")
        with self._lock:
            if self._closed:
                raise HistoryUnavailable("历史数据库客户端已关闭")
            if self._collection is None:
                from pymongo import MongoClient
                client = MongoClient(self._uri, serverSelectionTimeoutMS=self._timeout_ms,
                                     connectTimeoutMS=self._timeout_ms,
                                     socketTimeoutMS=self._timeout_ms, timeoutMS=self._timeout_ms)
                try:
                    collection = client[self._database][self._collection_name]
                    collection.create_index([("session_id", 1), ("query_id", 1), ("role", 1)],
                                            unique=True, name="history_session_turn_role_v2",
                                            partialFilterExpression={"query_id": {"$type": "string"}})
                    collection.create_index([("session_id", 1), ("ts", -1)],
                                            name="history_session_ts_v2")
                except Exception:
                    client.close()
                    raise
                self._client, self._collection = client, collection
                logger.info("[query_history] MongoDB 连接与历史索引已准备")
            return self._collection

    @staticmethod
    def _validate_identifier(value, name: str) -> str:
        if (not isinstance(value, str) or not value or len(value) > 128
                or value != value.strip() or any(ord(char) < 32 for char in value)):
            raise ValueError(f"{name} 必须为不含控制字符的非空字符串，最多 128 字符")
        return value

    @classmethod
    def _validate_message(cls, session_id, role, text, query_id, rewritten_query, item_names, ts):
        session_id = cls._validate_identifier(session_id, "session_id")
        query_id = str(uuid4()) if query_id is None else cls._validate_identifier(query_id, "query_id")
        if not isinstance(role, str) or role not in {"user", "assistant", "system"}:
            raise ValueError("role 只允许 user、assistant、system")
        if not isinstance(text, str) or not text.strip() or len(text) > 1_000_000:
            raise ValueError("text 必须为非空字符串，最多 1000000 字符")
        if not isinstance(rewritten_query, str) or len(rewritten_query) > 1_000_000:
            raise ValueError("rewritten_query 必须为字符串，最多 1000000 字符")
        item_names = [] if item_names is None else item_names
        if (not isinstance(item_names, list) or len(item_names) > 100
                or any(not isinstance(name, str) or not name.strip() or len(name) > 512 for name in item_names)):
            raise ValueError("item_names 必须为最多 100 个非空字符串组成的列表，每个最多 512 字符")
        ts = time.time_ns() // 1_000_000 if ts is None else ts
        if isinstance(ts, bool) or not isinstance(ts, int) or not 0 <= ts <= 253402300799999:
            raise ValueError("ts 必须为有效范围内的非负 Unix 毫秒整数")
        return {"session_id": session_id, "query_id": query_id, "role": role, "text": text,
                "rewritten_query": rewritten_query, "item_names": deepcopy(item_names), "ts": ts}

    @staticmethod
    def _read_timestamp(record: dict) -> int:
        """旧结构只在返回时换算，不向数据库写回迁移数据。"""
        for value in (record.get("ts"), record.get("created_at")):
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 253402300799999:
                return value
            if isinstance(value, str):
                try:
                    value = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    continue
            if isinstance(value, datetime):
                value = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
                millis = int(value.timestamp() * 1000)
                if 0 <= millis <= 253402300799999:
                    return millis
        return 0

    @classmethod
    def _public_record(cls, record: dict) -> dict:
        stamp = cls._read_timestamp(record)
        legacy_stamp = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc).isoformat()
        query_id, role = str(record.get("query_id", "")), str(record.get("role", ""))
        content = record.get("text", record.get("content", ""))
        if not isinstance(content, str):
            content = ""
        identifier = str(record.get("_id", f"{query_id}:{role}"))
        result = {"_id": identifier, "id": f"{query_id}:{role}" if query_id else identifier,
                  "session_id": str(record.get("session_id", "")), "query_id": query_id,
                  "role": role, "text": content, "content": content,
                  "ts": stamp, "created_at": legacy_stamp,
                  "rewritten_query": record.get("rewritten_query", ""),
                  "item_names": record.get("item_names", [])}
        for name in ("citations", "images", "image_urls", "status"):
            if name in record:
                result[name] = record[name]
        return result

    async def _run_blocking(self, function):
        """取消时等待底层 Mongo 线程结束，再释放外层会话预留或关闭客户端。"""
        def execute():
            from pymongo import timeout
            with timeout(self._timeout_ms / 1000):
                return function()
        task = asyncio.create_task(asyncio.to_thread(execute))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()  # 回收线程错误；对外仍保留取消语义，不输出异常正文。
            logger.info("[query_history] 已等待取消中的 MongoDB 操作结束")
            raise

    @log_async_step
    async def load_history(self, session_id: str, limit: int = 50) -> list[dict]:
        """返回最近 limit 条消息，按时间从旧到新排列。"""
        self._validate_identifier(session_id, "session_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit 必须为 1 到 200 的整数")
        def read():
            collection = self._get_collection()
            current = list(collection.find({"session_id": session_id, "ts": {"$exists": True}})
                           .sort([("ts", -1), ("_id", -1)]).limit(limit))
            legacy = list(collection.find({"session_id": session_id, "ts": {"$exists": False}})
                          .sort([("created_at", -1), ("_id", -1)]).limit(limit))
            records = {str(record["_id"]): self._public_record(record) for record in current + legacy}
            ordered = sorted(records.values(), key=lambda record: (record["ts"], record["_id"]))
            return ordered[-limit:]
        result = await self._run_blocking(read)
        logger.info("[query_history] 历史读取完成 | 会话=%s | 条数=%d", session_id, len(result))
        return result

    @log_async_step
    async def load_dialogue_state(self, session_id: str) -> dict:
        """仅恢复最新成功助手回合的快照；旧记录缺快照时从空状态开始。"""
        self._validate_identifier(session_id, "session_id")

        def read():
            collection = self._get_collection()
            identity = {"session_id": session_id, "role": "assistant", "$or": [
                {"status": "completed"}, {"status": "needs_clarification"},
                {"status": "insufficient_evidence"}, {"status": {"$exists": False}}]}
            current = list(collection.find({**identity, "ts": {"$exists": True}})
                           .sort([("ts", -1), ("_id", -1)]).limit(1))
            legacy = list(collection.find({**identity, "ts": {"$exists": False}})
                          .sort([("created_at", -1), ("_id", -1)]).limit(1))
            if not current and not legacy:
                return {}
            latest = max(current + legacy, key=lambda row: (self._read_timestamp(row), str(row["_id"])))
            value = latest.get("dialogue_state")
            if value is None or value == {}:
                return {}
            from app.query_process.dialogue.state import validate_dialogue_state
            return validate_dialogue_state(value)

        snapshot = await self._run_blocking(read)
        logger.info("[history.load_dialogue_state] 会话状态读取完成 | 已有快照=%s", bool(snapshot))
        return deepcopy(snapshot)

    @log_async_step
    async def load_messages(self, session_id: str, limit: int = 50) -> list[BaseMessage]:
        """读取最近历史并转为 LangChain 消息，保留顺序及独立的业务元数据。"""
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

        records = await self.load_history(session_id, limit=limit)
        message_types = {"user": HumanMessage, "assistant": AIMessage, "system": SystemMessage}
        messages = []
        for record in records:
            message_type = message_types.get(record["role"])
            if message_type is None:
                raise ValueError("历史记录包含不支持的消息角色")
            metadata = deepcopy({key: record[key] for key in (
                "session_id", "query_id", "rewritten_query", "item_names", "ts",
                "citations", "images", "image_urls", "status") if key in record})
            messages.append(message_type(content=record["text"], id=record["_id"],
                                         additional_kwargs=metadata))
        logger.info("[history.load_messages] LangChain 消息读取完成 | 会话=%s | 条数=%d",
                    session_id, len(messages))
        return messages

    async def _save_message(self, fields: dict, *, extra: dict | None = None,
                            insert_only: bool = False, preserve_text: bool = False) -> str:
        """所有写消息入口共用同一原子 upsert，ts 仅在首次创建时赋值。"""
        def write():
            from pymongo import ReturnDocument
            identity = {key: fields[key] for key in ("session_id", "query_id", "role")}
            inserted = {**identity, "ts": fields["ts"]}
            changes = {key: deepcopy(fields[key]) for key in ("text", "rewritten_query", "item_names")}
            changes.update(deepcopy(extra or {}))
            if "memory_outbox" in changes:
                inserted["memory_outbox"] = changes.pop("memory_outbox")
            if insert_only:
                inserted.update(changes)
                changes = {}
            elif preserve_text:
                inserted["text"] = changes.pop("text")
            update = {"$setOnInsert": inserted}
            if changes:
                update["$set"] = changes
            record = self._get_collection().find_one_and_update(
                identity, update, upsert=True, return_document=ReturnDocument.AFTER)
            if not isinstance(record, dict) or "_id" not in record:
                raise HistoryUnavailable("消息保存后未取得标识")
            return str(record["_id"])
        return await self._run_blocking(write)

    @log_async_step
    async def save_message(self, session_id: str, role: str, text: str, *,
                           query_id: str | None = None, rewritten_query: str = "",
                           item_names: list[str] | None = None, ts: int | None = None) -> str:
        """保存六字段消息；显式同轮次可更新正文/上下文，但保留第一次的 ts。"""
        fields = self._validate_message(session_id, role, text, query_id, rewritten_query, item_names, ts)
        identifier = await self._save_message(fields)
        logger.info("[history.save_message] 消息已保存 | 会话=%s | 任务=%s | 角色=%s",
                    fields["session_id"], fields["query_id"], fields["role"])
        return identifier

    @log_async_step
    async def update_user_context(self, session_id: str, query_id: str, *, text: str,
                                  rewritten_query: str, item_names: list[str]) -> None:
        """节点回填同轮用户上下文；缺失则建一条，重试保留原始 text 与 ts。"""
        self._validate_identifier(query_id, "query_id")
        if not isinstance(item_names, list):
            raise ValueError("item_names 必须为字符串列表")
        fields = self._validate_message(session_id, "user", text, query_id, rewritten_query, item_names, None)
        await self._save_message(fields, preserve_text=True)
        logger.info("[history.update_user_context] 上下文已保存 | 会话=%s | 任务=%s | 主体数=%d",
                    session_id, query_id, len(item_names))

    @log_async_step
    async def save_answer(self, session_id: str, query_id: str, text: str, *,
                          rewritten_query: str = "", item_names: list[str] | None = None,
                          image_urls: list[str] | None = None, citations: list[dict] | None = None,
                          status: str = "completed", dialogue_state: dict | None = None,
                          memory: dict | None = None) -> str:
        """同轮助手正文、图片和引用一起幂等更新；时间戳保持首次写入值。"""
        from kb.web.answer_payload import normalize_image_urls

        fields = self._validate_message(session_id, "assistant", text, query_id,
                                        rewritten_query, item_names, None)
        if status not in {"completed", "needs_clarification", "insufficient_evidence"}:
            raise ValueError("助手归档状态无效")
        if citations is None:
            citations = []
        if not isinstance(citations, list) or any(not isinstance(item, dict) for item in citations):
            raise ValueError("答案引用必须为对象列表")
        images = normalize_image_urls([] if image_urls is None else image_urls)
        if dialogue_state is not None:
            from app.query_process.dialogue.state import validate_dialogue_state
            snapshot = validate_dialogue_state(dialogue_state)
        else:
            snapshot = {}
        extra = {}
        if memory:
            from app.customer_memory.queue import event
            extra.update(memory_scope=memory["scope"], memory_refs=memory.get("refs", []),
                         memory_control=bool(memory.get("control")))
            if memory.get("extract"):
                extra["memory_outbox"] = event(memory["scope"], "extract", query_id)
        identifier = await self._save_message(fields, extra={**extra, "citations": deepcopy(citations),
            "image_urls": images, "images": deepcopy(images), "status": status,
            "dialogue_state": deepcopy(snapshot)})
        logger.info("[history.save_answer] 助手答案已保存 | 图片数=%d | 引用数=%d", len(images), len(citations))
        return identifier

    @log_async_step
    async def append_user(self, session_id: str, query_id: str, content: str) -> None:
        """用会话、轮次、角色唯一键幂等保存用户问题。"""
        self._validate_identifier(query_id, "query_id")
        fields = self._validate_message(session_id, "user", content, query_id, "", [], None)
        await self._save_message(fields, insert_only=True)
        logger.info("[query_history] 用户消息已保存 | 会话=%s | 任务=%s", session_id, query_id)

    @log_async_step
    async def complete_turn(self, session_id: str, query_id: str, metadata: dict, result: dict) -> None:
        """更新改写/主体；仅保存实际完成或追问的助手回答，不保存占位提示。"""
        self._validate_identifier(session_id, "session_id")
        self._validate_identifier(query_id, "query_id")
        if not isinstance(metadata, dict) or not isinstance(result, dict):
            raise ValueError("历史元数据和结果必须为字典")
        if result.get("status") not in {"completed", "needs_clarification", "stub", "failed"}:
            raise ValueError("历史结果状态不正确")
        answer = result.get("answer", "")
        if not isinstance(answer, str):
            raise ValueError("历史答案必须为字符串")
        citations = result.get("citations", [])
        images = result.get("image_urls", result.get("images", []))
        if not isinstance(citations, list) or not isinstance(images, list):
            raise ValueError("引用和图片必须为列表")
        if any(not isinstance(citation, dict) for citation in citations):
            raise ValueError("答案引用必须为对象列表")
        from kb.web.answer_payload import normalize_image_urls
        images = normalize_image_urls(images)
        rewritten_query, item_names = metadata.get("rewritten_query", ""), metadata.get("item_names", [])
        snapshot = None
        if result["status"] in {"completed", "needs_clarification"} and "dialogue_state" in metadata:
            from app.query_process.dialogue.state import validate_dialogue_state
            snapshot = validate_dialogue_state(metadata["dialogue_state"])
        if not isinstance(item_names, list):
            raise ValueError("item_names 必须为字符串列表")
        # 所有类型先验证，再进行任何写入；空答案不产生助手文档。
        self._validate_message(session_id, "assistant", answer or "_", query_id,
                               rewritten_query, item_names, None)
        def read_user():
            return self._get_collection().find_one({"session_id": session_id,
                                                    "query_id": query_id, "role": "user"})
        user = await self._run_blocking(read_user)
        if not isinstance(user, dict):
            raise ValueError("本轮用户消息不存在，无法完成历史归档")
        await self.update_user_context(session_id, query_id, text=user.get("text", user.get("content", "")),
                                       rewritten_query=rewritten_query, item_names=item_names)
        if (result["status"] in {"completed", "needs_clarification"} and answer
                and not result.get("history_assistant_saved", False)):
            from utils.mongo_history_utils import save_chat_message
            await save_chat_message(session_id, "assistant", answer, rewritten_query, item_names,
                                    query_id=query_id, store=self, image_urls=images,
                                    citations=citations, status=result["status"], dialogue_state=snapshot,
                                    **({"memory": metadata["memory"]} if "memory" in metadata else {}))
        logger.info("[query_history] 本轮历史更新完成 | 会话=%s | 任务=%s | 状态=%s",
                    session_id, query_id, result.get("status"))

    @log_async_step
    async def clear_session(self, session_id: str) -> int:
        """只清除指定会话文档，不删除集合或其他会话。"""
        self._validate_identifier(session_id, "session_id")
        def delete():
            return self._get_collection().delete_many({"session_id": session_id}).deleted_count
        count = await self._run_blocking(delete)
        logger.info("[query_history] 会话历史已清空 | 会话=%s | 删除条数=%d", session_id, count)
        return count

    @log_async_step
    async def close(self) -> None:
        self._closed = True
        def close_client():
            # 若首次连接还在线程中建立，等待它退出同一锁后再关闭。
            with self._lock:
                if self._client is not None:
                    self._client.close()
                    self._client = self._collection = None
        await self._run_blocking(close_client)
