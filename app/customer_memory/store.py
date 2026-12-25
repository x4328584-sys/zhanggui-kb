"""前台仅修改本地权威状态。每次更正创建新文档，旧 ID 终身停用。"""
import re
import time
from uuid import uuid4

from .facts import BUDGET, PRIVATE, TTL, budget_scope, record_slot, sanitize, slot, valid
from app.query_process.tuning import current_query_tuning
from workflow_logging import logger
from .queue import Queue, event, identity


class Conflict(Exception):
    pass


def alive(scope):
    return {"scope": scope, "status": "active", "expires": {"$gt": time.time()}}


def _derived_turns(history, affected):
    """短追问可能早于需求入账，旧推荐尚无 memory_refs。沿用户回合截断直接依赖。"""
    from app.query_process.dialogue.followup import applies
    from app.recommendation.printers import follow_up
    previous = None
    hidden = set(affected)
    for i, msg in enumerate(history):
        if msg["role"] != "user":
            continue
        qid, text = msg.get("query_id"), msg["text"]
        if qid and qid not in hidden:
            if follow_up(text) and any(row.get("query_id") in affected for row in history[max(0,i-12):i]):
                hidden.add(qid)
            elif previous in hidden and (applies(text, None) or re.fullmatch(
                    r"(?:选择?|第)?\s*(?:[0-9]{1,2}|[一二三])\s*(?:个|项|款)?[。！]?", text)):
                hidden.add(qid)
        previous = qid
    logger.info("[dialogue32.history] 已失效轮次=%d | 连带隔离=%d", len(affected), len(hidden)-len(affected))
    return hidden


class Store(Queue):
    def history_references(self, scope, sid, messages):
        """仅供历史页使用。按归档顺序保留角标，失效条目不再展示原文。"""
        answers = {m["query_id"]: m["text"] for m in messages if m["role"] == "assistant"}
        if not answers:
            return {}
        saved = self.history.find({"session_id": sid, "role": "assistant", "memory_scope": scope,
                                   "query_id": {"$in": list(answers)}}, {"query_id": 1, "memory_refs": 1})
        refs = {row["query_id"]: row["memory_refs"] for row in saved if row.get("memory_refs")}
        ids = {doc for docs in refs.values() for doc in docs}
        if not ids:
            return {}
        facts = {r["_id"]: r for r in self.records.find(
            {**alive(scope), "_id": {"$in": list(ids)}}, {"category": 1, "fact_text": 1})}
        result = {}
        for qid, docs in refs.items():
            result[qid] = []
            for i, doc in enumerate(docs, 1):
                fact = facts.get(doc)
                result[qid].append({"marker": f"M{i}", "cited": f"[M{i}]" in answers[qid],
                                    "category": fact["category"] if fact else "",
                                    "text": fact["fact_text"] if fact else "该条记忆已失效"})
        logger.info("[memory.history] 恢复依据 | 回合=%d | 有效=%d | 失效=%d",
                    len(refs), len(facts), len(ids)-len(facts))
        return result

    def authorize_session(self, scope, sid, *, create, legacy=False):
        bound = self.sessions.find_one({"_id": sid})
        if not bound:
            exists = self.history.find_one({"session_id": sid}, {"_id": 1})
            if exists and not legacy:
                return False
            if not exists and not create:
                return True
            self.sessions.update_one({"_id": sid}, {"$setOnInsert": {"scope": scope}}, upsert=True)
            bound = self.sessions.find_one({"_id": sid})
        return bool(bound and bound["scope"] == scope)

    def active(self, scope, ids=None, limit=100):
        query = alive(scope)
        if ids is not None:
            query["_id"] = {"$in": list(ids)}
        rows = list(self.records.find(query).sort([("created",-1), ("_id",-1)]).limit(limit))
        if ids is not None:
            rows.sort(key=lambda r: ids.index(r["_id"]))
        return rows

    def mutation_candidates(self, scope):
        """更正和遗忘在当前客户的全部有效记录内消歧，排除任务和历史元数据。"""
        fields = {"_id": 1, "category": 1, "fact_text": 1, "slot": 1}
        return list(self.records.find(alive(scope), fields).sort([("created", -1), ("_id", -1)]))

    def build(self, scope, cat, text, source, created=None):
        if not valid(text, cat):
            raise ValueError("只接受一条有效的客户自述")
        created = time.time() if created is None else created
        doc = identity(scope, source, cat, text)
        ttl = 7*86400 if BUDGET.search(text) else TTL.get(cat)
        return {"_id": doc, "scope": scope, "category": cat, "fact_text": text,
                "created": created, "expires": created + ttl if ttl else 253402300799,
                "source": source, "sources": [source], "slot": slot(cat, text), "status": "active",
                "memory_outbox": event(scope, "retain", doc)}

    def insert(self, row):
        self.records.update_one({"_id": row["_id"]}, {"$setOnInsert": row}, upsert=True)

    def materialize(self, record):
        next_row = record["successor"]
        if (not isinstance(next_row, dict) or not record.get("scope")
                or next_row.get("scope") != record["scope"] or not next_row.get("_id")
                or next_row["_id"] != record.get("replaced_by") or next_row["_id"] == record["_id"]):
            raise Conflict()
        self.insert(next_row)
        self.records.update_one({"_id": record["_id"], "replaced_by": next_row["_id"]},
                                {"$unset": {"successor": ""}})

    def retire(self, scope, doc, successor=None, *, expired=False, automatic=False):
        change = {"status": "expired" if expired else "forgotten", "ended": time.time(),
                  "memory_outbox": event(scope, "delete", doc)}
        if successor:
            if successor["scope"] != scope or successor["_id"] == doc:
                raise Conflict()
            change.update(status="replaced", successor=successor, replaced_by=successor["_id"])
        match = {"_id": doc, "scope": scope, "status": "active"}
        if automatic:
            # 记录实际停用时间，同时单独保存替换它的来源时间，防止积压任务被误挡。
            cutoff = successor["created"]
            change["source_cutoff"] = cutoff
            match["created"] = {"$lt": cutoff}
            match["$or"] = [{"source_version": {"$exists": False}}, {"source_version": {"$lt": cutoff}}]
        if expired:
            match["expires"] = {"$lte": time.time()}
        if not self.records.update_one(match, {"$set": change}).matched_count:
            raise Conflict()
        if successor:
            self.materialize({"_id": doc, "scope":scope, **change})

    def edit(self, scope, doc, text, source=None):
        rows = self.active(scope, [doc])
        if not rows:
            raise Conflict()
        old_slot = record_slot(rows[0])
        if old_slot.startswith("budget:") and budget_scope(text) == "budget:通用" and old_slot != "budget:通用":
            # 通用修改指令经用户选中具体预算后，沿用该预算的品类和计价单位。
            _, product, *unit = old_slot.split(":")
            text = ("" if product == "通用" else product) + "".join(unit) + "预算" + re.split(
                "预算|花费上限|最多花", text, maxsplit=1)[-1]
        new = self.build(scope, rows[0]["category"], text, source or "edit-" + uuid4().hex)
        if new["slot"] and new["slot"] != old_slot and any(
                record_slot(r) == new["slot"] for r in self.records.find(alive(scope))):
            raise ValueError("该范围已有记录")
        self.retire(scope, doc, new)
        return new

    def maintain(self):
        restored = skipped = 0
        for row in self.records.find({"successor": {"$exists": True}}).batch_size(20):
            try:
                self.materialize(row)
            except Conflict:
                skipped += 1
                continue
            restored += 1
            if restored == 20:
                break
        if skipped:
            logger.warning("[memory.maintain] 后继校验失败 | 跳过=%d | 已恢复=%d", skipped, restored)
        for row in self.records.find({"status": "active", "expires": {"$lte": time.time()}}).limit(20):
            try:
                self.retire(row["scope"], row["_id"], expired=True)
            except Conflict:
                pass
        self.dispatch()

    def source(self, job):
        answer = self.history.find_one({"query_id": job["target"], "role": "assistant",
            "memory_scope": job["scope"], "memory_outbox._id": job["_id"]})
        if not answer:
            return None
        return self.history.find_one({"session_id": answer["session_id"], "query_id": job["target"],
                                      "role": "user"})

    def _blocks_replay(self, match, created):
        # 历史自动替换没有 source_cutoff，可从同一客户的后继版本取回来源时间。
        fields = {"scope":1, "status":1, "source_cutoff":1, "replaced_by":1, "successor":1}
        for prior in self.records.find({**match, "ended":{"$gte":created}}, fields):
            if prior["status"] != "replaced":
                return True
            if prior.get("successor"):
                self.materialize(prior)
            cutoff = prior.get("source_cutoff")
            if cutoff is None:
                successor = self.records.find_one({"scope":match["scope"], "_id":prior.get("replaced_by")},
                                                  {"created":1})
                if not successor:
                    return True
                cutoff = successor["created"]
            if cutoff >= created:
                return True
        return False

    def commit(self, job, facts):
        user = self.source(job)
        if not user:
            return
        scope = job["scope"]
        for cat, text in facts:
            row = self.build(scope, cat, text, job["target"], user["ts"]/1000)
            if self.records.find_one({"_id": row["_id"]}):
                continue
            keys = [{"fact_text": text}]
            if row["slot"]:
                keys.append({"slot": row["slot"]})
            if row["slot"].startswith("budget:"):
                legacy = self.records.find({"scope": scope, "category": cat, "slot": {"$in":["", None]},
                                            "$or":[{"status":"active"}, {"ended":{"$gte":row["created"]}}]})
                keys.append({"_id":{"$in":[r["_id"] for r in legacy if record_slot(r)==row["slot"]]}})
            match = {"scope": scope, "$or": keys}
            if self._blocks_replay(match, row["created"]):
                logger.info("[memory.commit] 跳过失效来源")
                continue
            old = list(self.records.find({**match, **alive(scope)}).limit(2))
            duplicate = next((r for r in old if r["fact_text"] == text), None)
            if duplicate:
                updated = self.records.update_one({"_id":duplicate["_id"], **alive(scope)}, {
                    "$addToSet":{"sources":job["target"]},
                    "$max":{"source_version":max(row["created"], duplicate["created"])}})
                if not updated.matched_count:
                    raise Conflict()
                continue
            if any(r.get("source_version", r["created"]) >= row["created"] for r in old):
                logger.info("[memory.commit] 跳过过时来源")
                continue
            if len(old)>1 and row["slot"]:
                logger.warning("[memory.commit] 同范围多条记录 | 跳过自动替换")
                continue
            if len(old)==1 and row["slot"]:
                self.retire(scope, old[0]["_id"], row, automatic=True)
            else:
                self.insert(row)

    def model_history(self, scope, history, snapshot, *, for_review=False):
        # 归档原文只供前端。失效轮次重建有效分句，丢弃引用过旧记录的回答与控制指令。
        qids = [h["query_id"] for h in history if h.get("query_id")]
        meta = list(self.history.find({"memory_scope": scope, "query_id": {"$in": qids}},
                                      {"query_id": 1, "memory_refs": 1, "memory_control": 1}))
        refs = {r["query_id"]: r.get("memory_refs", []) for r in meta}
        skip = {r["query_id"] for r in meta if r.get("memory_control")}
        ids = list({doc for row in refs.values() for doc in row})
        rows = list(self.records.find({"scope": scope, "$or":[{"sources":{"$in":qids}}, {"_id":{"$in":ids}}]}))
        inactive = [r for r in rows if r["status"] != "active" or r["expires"] <= time.time()]
        bad = {r["_id"] for r in inactive}
        dialogue32 = not for_review and getattr(current_query_tuning(), "dialogue32", False)
        if dialogue32:
            bad.update(set(ids) - {r["_id"] for r in rows})
        affected = {qid for r in inactive for qid in r["sources"]}
        affected.update(q for q, values in refs.items() if bad.intersection(values))
        if dialogue32 and affected:
            affected = _derived_turns(history, affected)
        # 仅投影同一客户、同一会话上一轮直接推荐的有序标准名。旧正文不参与序号解析。
        last_list = (snapshot.get("last_task_id") if dialogue32
                     and not (snapshot.get("last_intent") or snapshot.get("pending")
                              or snapshot.get("confirmed_entities")) else None)
        result = []
        for msg in history:
            qid = msg.get("query_id")
            if qid in skip:
                # 查账和回顾本身也是用户提过的问题。仅允许在前端回顾原问题，
                # 仍排除回答、管理指令及受失效记忆影响的内容。
                if not for_review or msg["role"] != "user":
                    continue
                from . import lookup, review
                if lookup.select(msg["text"], []) is None and review.intent(msg["text"]) is None:
                    continue
            if qid in affected:
                text = "，".join(r["fact_text"] for r in rows if qid in r["sources"] and r["_id"] not in bad
                                and msg["role"]=="user")
                # 只有助手引用过已失效条件时，保留不含任何条件的用户选购主题。
                # 不放行型号、金额、自由文本、失效事实来源或任何旧回复。
                if (not text and msg["role"]=="user" and not any(qid in r["sources"] for r in inactive)
                        and re.fullmatch(r"(?:请|帮我|给我|请帮我)?推荐(?:一台|一款|个|一下)?"
                                         r"(?:打印机|显示器|笔记本|台式机|平板|网关|路由器|网桥|网络集中器|烫金机)[。？?]?",
                                         msg["text"])):
                    text = msg["text"]
            else:
                text = msg["text"]
            if text:
                cleaned = sanitize(text) if PRIVATE.search(text) else text
                if cleaned:
                    entry = {"role":msg["role"], "content":cleaned,
                             **({"query_id":qid} if for_review else {})}
                    if (last_list and qid == last_list and qid in refs and qid not in affected
                            and msg["role"] == "assistant" and msg.get("status") == "completed"
                            and isinstance(msg.get("item_names"),list) and msg.get("item_names")):
                        entry["item_names"] = list(msg["item_names"])
                        logger.info("[dialogue32.history] 已投影上一轮选购序号 | 候选=%d", len(entry["item_names"]))
                    result.append(entry)
        if affected and (snapshot.get("last_task_id") in affected or not snapshot.get("last_task_id")):
            snapshot = {**snapshot, "confirmed_entities":[]}
            if snapshot.get("pending") and snapshot["pending"].get("pending_type") != "memory":
                snapshot["pending"] = None
        return result, snapshot
