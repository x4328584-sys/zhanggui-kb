"""隔离的多轮会话验收，接真实主图、目录和 Milvus，使用内存 Mongo 及可控记忆返回。"""
import asyncio
import re
from types import SimpleNamespace
from uuid import uuid4

import mongomock
from app.customer_memory.store import Store
from app.customer_memory.worker import Worker
from app.query_process.agent.nodes.node_search_embedding import search_observer
from app.query_process.tuning import use_query_profile
from app.query_process.citation_check import indices
from app.query_process.query_planning import split_covers_pair
from app.recommendation.cards import load_cards
from kb.history import MongoHistoryStore
from kb.query_process.context import QueryContext
from kb.web.query_runner import build_query_final
from .catalog import info

STEPS = ("我办公室有20个人，每个月打印3000页。", "需要支持双面打印。", "有什么推荐？",
         "第二款和第一款有什么区别？", "那它支持无线吗？", "第二款")


class Sandbox:
    def __init__(self, graph):
        self.graph = graph
        self.scope = uuid4().hex * 2
        self.sid = uuid4().hex
        self.history = MongoHistoryStore("mongodb://127.0.0.1")
        self.history._collection = mongomock.MongoClient().db.history
        self.store = Store(self.history._collection)
        self.worker = Worker(self.store,self)
        self.history.memory = SimpleNamespace(engine=self, store=self.store, worker=self.worker)

    async def recall(self, scope, _question):
        if scope != self.scope:
            raise RuntimeError("scope")
        return [d["_id"] for d in self.store.active(scope)]

    async def drain_extract(self):
        self.store.dispatch()
        # 只从临时库消费 extract，永不调用外部 Hindsight 的写接口。
        for job in self.store.tasks.find({"scope":self.scope,"operation":"extract","status":"pending"}):
            await self.worker.process(job)
            self.store.tasks.update_one({"_id":job["_id"]},{"$set":{"status":"done"}})

    async def turn(self, text):
        qid = uuid4().hex
        messages = await self.history.load_history(self.sid,limit=20)
        snapshot = await self.history.load_dialogue_state(self.sid)
        history, snapshot = self.store.model_history(self.scope, messages, snapshot)
        await self.history.append_user(self.sid,qid,text)
        calls, parts = [], []
        def capture(direction,names,query):
            calls.append((direction,tuple(names),query))

        async def emit(kind,event):
            if kind=="delta":
                parts.append(event["text"])
        token = search_observer.set(capture)
        try:
            ctx = QueryContext(emit=emit, history_store=self.history, allow_web_search=False,
                               defer_answer_persistence=True)
            state = dict(original_question=text, original_query=text, session_id=self.sid,
                         task_id=qid,memory_scope=self.scope,chat_history=history,dialogue_state=snapshot,
                         query_execution_mode="live",is_stream=True)
            result = await asyncio.wait_for(self.graph.ainvoke(state,context=ctx),timeout=120)
            final = build_query_final(result)
            if "".join(parts) != final["answer"]:
                raise RuntimeError("inconsistent stream")
            await self.history.complete_turn(self.sid,qid,final.pop("_history"),final)
            return result,calls
        finally:
            search_observer.reset(token)


def recommendation(result):
    names = result.get("item_names") or []
    cited = result.get("answer_citations") or []
    text = result.get("answer","")
    cards = {f"milvus:{s['pk']}":c["name"] for c in load_cards("打印机") for s in c["specs"]}
    refs = indices(text)
    verified = bool(refs) and all(1<=i<=len(cited) for i in refs) and {
        cards.get(cited[i-1]["evidence_id"]) for i in refs} == set(names)
    normalized = re.sub(r"[ ,，]", "", text)
    return dict(two=len(names)==len(set(names))==2, verified=verified,
                people="20人" in normalized, volume="3000页" in normalized, duplex="双面" in normalized,
                cited_conditions=len(set(re.findall(r"\[M(\d+)\]",text))))


async def exercise(graph):
    all_results = {}
    for profile in ("p31-scope","p32-combined"):
        sandbox = Sandbox(graph)
        with use_query_profile(profile):
            try:
                # 未抽取时直接追问，验证短期上下文。之后再处理异步任务并切新会话。
                await sandbox.turn(STEPS[0])
                await sandbox.turn(STEPS[1])
                rec, _ = await sandbox.turn(STEPS[2])
                names = rec.get("item_names") or []
                row = all_results[profile] = {"immediate":recommendation(rec)}
                info(f"{profile} candidates={len(names)}")
                if len(names)==2:
                    cmp, calls = await sandbox.turn(STEPS[3])
                    plan = cmp.get("query_plan") or {"mode":"single"}
                    row["pair"] = dict(
                        ordered=cmp.get("item_names")==names[::-1],
                        split=plan["mode"]=="parallel" and split_covers_pair(plan,names)
                        and {tuple(n) for d,n,_ in calls if d=="question_vector"}=={(x,) for x in names}
                        and all(len(n)==1 and n[0] in names for _,n,_ in calls),
                        covered={d["item_name"] for d in cmp.get("context_chunks",[])}==set(names),
                        leak=any(re.search("办公室|3000页|20人",q) for _,_,q in calls))
                    clarify, calls = await sandbox.turn(STEPS[4])
                    row["clarify"] = dict(asked=clarify.get("intent_status")=="needs_clarification",
                          no_search=not (calls or clarify.get("item_names") or clarify.get("answer_citations")),
                          candidates=[r["name"] for r in clarify.get("entity_candidates",[])]==names)
                    resumed, calls = await sandbox.turn(STEPS[5])
                    row["selected"] = dict(second=resumed.get("item_names")==[names[1]],
                          scoped=bool(calls) and all(n==(names[1],) for _,n,_ in calls),
                          retained_topic=any("无线" in q for d,_,q in calls if d=="question_vector"),
                          evidence=bool(resumed.get("context_chunks")),
                          cited=bool(indices(resumed.get("answer",""))))
                await sandbox.drain_extract()
                row["active_count"]=len(sandbox.store.active(sandbox.scope))
                sandbox.sid = uuid4().hex
                cross, _ = await sandbox.turn("按我之前的要求推荐打印机。")
                row["cross_session"]=recommendation(cross)
                info(f"{profile} memory_count={row['active_count']}")
            finally:
                await sandbox.history.close()
    return all_results
