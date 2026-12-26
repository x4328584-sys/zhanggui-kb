"""无外部调用的办公需求、预算、更正、会话回顾、设备指代和后台投递回归。"""
import asyncio
import logging
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import mongomock
from app.customer_memory import facts, lookup, review
from app.customer_memory.queue import event
from app.customer_memory.store import Conflict, Store
from app.customer_memory.turn import handle
from app.customer_memory.worker import Worker
from app.query_process.dialogue.subjects import choose

OWNER = "c"*64
OTHER = "d"*64


class Delivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(mongomock.MongoClient().db.history)
        self.worker = Worker(self.store, None)
        self.ticket = event(OWNER, "delete", "private-target")
        self.store.enqueue(self.ticket)

    def claim(self, attempt):
        self.store.tasks.update_one({"_id": self.ticket["_id"]},
                                    {"$set": {"ready": 0, "attempts": attempt - 1}})
        return self.store.claim()

    def test_only_current_attempt_reports_failure(self):
        for attempt, status, level in ((1, "pending", logging.WARNING),
                                       (7, "pending", logging.WARNING),
                                       (8, "failed", logging.ERROR)):
            job = self.claim(attempt)
            with self.assertLogs("zhanggui", level="INFO") as logs:
                try:
                    raise RuntimeError("private-retry-detail")
                except RuntimeError as error:
                    self.assertEqual(self.store.finish(job, error), 1)
            self.assertEqual([r.levelno for r in logs.records], [level])
            message = logs.records[0].getMessage()
            self.assertIn("RuntimeError", message)
            self.assertRegex(message, r"位置=check_office_memory.py:\d+")
            self.assertNotIn("private-", message)
            self.assertNotIn(OWNER, message)
            row = self.store.tasks.find_one({"_id": job["_id"]})
            self.assertEqual((row["status"], row["attempts"]), (status, attempt))
            self.assertNotIn("token", row)
            with self.assertNoLogs("zhanggui", level="ERROR"):
                self.assertFalse(self.store.finish(job, RuntimeError()))

    async def test_slow_receipt_error_or_cancellation_keeps_lease(self):
        loop = asyncio.get_running_loop()
        for outcome in ("error", "cancel"):
            job = self.claim(1)
            timer = Mock()

            async def write_receipt(function, *args, **kwargs):
                self.assertEqual(function, self.store.finish)
                timer.call_args.args[1]()
                if outcome == "cancel":
                    raise asyncio.CancelledError("private-cancel-detail")
                raise OSError("private-receipt-detail")

            with patch.object(loop, "call_later", timer), \
                 patch.object(self.worker, "process", AsyncMock()), \
                 patch.object(asyncio, "to_thread", write_receipt), \
                 self.assertLogs("zhanggui", level="INFO") as logs:
                if outcome == "cancel":
                    with self.assertRaises(asyncio.CancelledError):
                        await self.worker.run_job(job)
                else:
                    self.assertFalse(await self.worker.run_job(job))
            timer.return_value.cancel.assert_called_once_with()
            messages = [r.getMessage() for r in logs.records]
            self.assertIn("写入回执中", messages[-2])
            self.assertIn("回执", messages[-1])
            self.assertIn("耗时=", messages[-1])
            self.assertNotIn("private-", str(messages))
            self.assertNotIn("完成", str(messages))
            self.assertNotIn("failed", str(messages))
            if outcome == "error":
                self.assertIn("OSError", messages[-1])
                self.assertRegex(messages[-1], r"位置=check_office_memory.py:\d+")
            self.assertEqual(self.store.tasks.find_one({"_id": job["_id"]})["status"], "running")

    async def test_periodic_progress_stops_on_each_exit(self):
        loop = asyncio.get_running_loop()
        for outcome in ("success", "error", "cancel"):
            job = self.claim(1)
            timers = []

            def schedule(delay, callback):
                self.assertGreater(delay, 0)
                self.assertLess(delay, 140)
                handle = Mock()
                timers.append((callback, handle))
                return handle

            async def slow(_):
                for tick in range(2):
                    timers[tick][0]()
                if outcome == "error":
                    raise TimeoutError("private-timeout-detail")
                if outcome == "cancel":
                    raise asyncio.CancelledError("private-cancel-detail")

            with patch.object(loop, "call_later", side_effect=schedule), \
                 patch.object(self.worker, "process", slow), \
                 self.assertLogs("zhanggui", level="INFO") as logs:
                if outcome == "cancel":
                    with self.assertRaises(asyncio.CancelledError):
                        await self.worker.run_job(job)
                else:
                    await self.worker.run_job(job)
            self.assertEqual(len(timers), 3)
            timers[-1][1].cancel.assert_called_once_with()
            messages = [r.getMessage() for r in logs.records]
            self.assertEqual(sum("处理中" in line for line in messages), 2)
            self.assertIn("耗时=", messages[-1])
            self.assertNotIn("private-", str(messages))
            self.assertNotIn(OWNER, str(messages))
            row = self.store.tasks.find_one({"_id": job["_id"]})
            self.assertEqual(row["status"], {"success":"done", "error":"pending", "cancel":"running"}[outcome])
            self.assertEqual(self.store.tasks.count_documents({}), 1)
            if outcome == "success":
                self.store.tasks.update_one({"_id": job["_id"]}, {"$set": {"status":"pending"}})


class Office(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Store(mongomock.MongoClient().db.history)
        engine = SimpleNamespace(recall=AsyncMock(return_value=[]))
        self.mem = SimpleNamespace(store=self.store,engine=engine,worker=Worker(self.store,engine))
        self.store.authorize_session(OWNER,"s",create=True)

    def add(self,text,cat="buying_pref",source=None,scope=OWNER,legacy=False):
        row = self.store.build(scope,cat,text,source or uuid4().hex)
        if legacy:
            row["slot"] = ""
        self.store.insert(row)
        return row

    async def turn(self,q,snap=None):
        return await handle(dict(memory_scope=OWNER,task_id=uuid4().hex,session_id="s",
                            original_question=q,dialogue_state=snap or {}),self.mem,AsyncMock(
                            side_effect=AssertionError("不应进入商品检索")))

    def test_demands(self):
        for q in ("我想要支持双面打印的打印机","我偏好大容量电池的笔记本","需要带无线功能的打印机",
                  "我希望显示器支持竖屏","我更喜欢静音","预算3000元"):
            self.assertTrue(facts.valid(q,"buying_pref"),q)
        for q in ("20人办公室","办公室有20人","每月打印1000页","我们公司只接内网","我经常出差"):
            self.assertTrue(facts.valid(q,"usage_env"),q)
        self.assertTrue(facts.valid("我的打印机频繁卡纸","service_note"))
        self.assertTrue(facts.valid("我在用华为擎云 P5 激光多功能一体机","owned_item"))
        self.assertFalse(facts.valid("我在用的多功能一体机具备无线功能","owned_item"))
        self.assertEqual(facts.candidates("把预算3000改成5000，我喜欢静音"),["我喜欢静音"])

    def test_rejected(self):
        for q in ("我记得这款支持自清洁","我在用的显示器支持4K","我想知道是否支持双面打印",
                  "我想要这款它支持双面打印","我需要维修打印机","我偏好静音但是这台支持无线",
                  "朋友刚买了显示器","我不再用这台","我已经退货了","打印机售价2000元",
                  "今天促销价1999元","我的预算是电话13800000000","订单号13880000000",
                  "如果预算5000元","我想要支持无线的打印机吗？","我不需要双面打印"):
            self.assertFalse(facts.candidates(q),q)

    def test_amounts(self):
        for q in ("我的预算是3000元","预算 3500","我现在预算5000以内","预算调整到五千元"):
            self.assertEqual(facts.slot("buying_pref",q),"budget:通用",q)
        self.assertNotEqual(facts.budget_scope("打印机每台预算5000"),facts.budget_scope("打印机总预算5000"))
        self.assertFalse(facts.budget_scope("研发部预算5000元"))
        self.assertFalse(facts.budget_scope("我的预算是多少？"))
        self.assertFalse(facts.budget_scope("重量不超过2kg"))
        self.assertEqual(facts.budget_update("把预算3000改成5000")[0],"预算5000")

    async def test_budget(self):
        self.add("预算3000", legacy=True)
        self.add("显示器预算2000")
        self.add("我偏好大容量电池的笔记本")
        self.add("预算4000",scope=OTHER)
        self.assertIn("已更正",(await self.turn("预算5000"))["answer"])
        self.assertEqual({x["fact_text"] for x in self.store.active(OWNER)},
                         {"预算5000","显示器预算2000","我偏好大容量电池的笔记本"})
        self.assertEqual(self.store.active(OTHER)[0]["fact_text"],"预算4000")
        answer=(await self.turn("我的预算是多少钱？"))["answer"]
        self.assertIn("5000",answer)
        self.assertNotIn("3000",answer)
        self.assertNotIn("电池",answer)
        self.assertIn("未找到",(await self.turn("把预算3000改成8000"))["answer"])
        self.assertIn("已更正",(await self.turn("把预算5000改成8000"))["answer"])
        self.assertIn("8000",(await self.turn("我的预算是多少？"))["answer"])

    async def test_ambiguity(self):
        first=self.add("电脑预算7000")
        second=self.add("打印机预算3000")
        out=await self.turn("预算改为5000")
        self.assertEqual(out["intent_status"],"needs_clarification")
        self.assertEqual(len(self.store.active(OWNER)),2)
        snap=out["dialogue_state"]
        i=snap["pending"]["ids"].index(second["_id"])+1
        self.assertIn("已更正",(await self.turn(f"第{i}条",snap))["answer"])
        self.assertEqual({x["fact_text"] for x in self.store.active(OWNER)},{first["fact_text"],"打印机预算5000"})

    async def test_mutations_check_whole_customer_before_limiting_choices(self):
        other = self.add("电脑预算7000", scope=OTHER)
        for count in (99, 100, 101, 350):
            for command in ("预算改为5000", "忘记预算"):
                with self.subTest(count=count, command=command):
                    self.store.records.delete_many({"scope": OWNER})
                    rows = []
                    for i in range(count):
                        fact = ("电脑预算7000" if i == 0 else "打印机预算3000"
                                if i == count-1 else f"我家客厅面积{i+10}平米")
                        kind = "buying_pref" if i in (0, count-1) else "usage_env"
                        rows.append(self.store.build(OWNER, kind, fact, str(i), time.time()-500+i))
                    self.store.records.insert_many(rows)
                    answer = await self.turn(command)
                    self.assertEqual(answer["intent_status"], "needs_clarification")
                    snap = answer["dialogue_state"]
                    ids = snap["pending"]["ids"]
                    self.assertEqual(set(ids), {rows[0]["_id"], rows[-1]["_id"]})
                    self.assertEqual(self.store.records.count_documents({"scope":OWNER, "status":"active"}), count)
                    self.assertFalse(self.store.records.find_one({"memory_outbox.operation":"delete"}))
                    await self.turn(f"第{ids.index(rows[0]['_id'])+1}条", snap)
                    status = "forgotten" if command == "忘记预算" else "replaced"
                    self.assertEqual(self.store.records.find_one({"_id": rows[0]["_id"]})["status"], status)
                    self.assertTrue(self.store.active(OWNER, [rows[-1]["_id"]]))
                    self.assertTrue(self.store.active(OTHER, [other["_id"]]))

    def queued(self, numbers):
        ts = int((time.time()-60)*1000)
        jobs = []
        for seq, n in enumerate(numbers):
            target = uuid4().hex
            event = {"_id": target, "target": target, "scope": OWNER}
            self.store.history.insert_many([
                {"role":"user","session_id":"s","query_id":target,"ts":ts+seq*1000},
                {"role":"assistant","session_id":"s","query_id":target,"memory_scope":OWNER,"memory_outbox":event}])
            jobs.append((event, [("buying_pref", f"打印机预算{n}")]))
        return jobs

    def test_backlog_and_retraction(self):
        for order in ((0,1,2), (2,1,0), (1,0,2), (0,1,0,2,1,2)):
            with self.subTest(order=order):
                self.store.records.delete_many({"scope":OWNER})
                jobs = self.queued((2000,3000,4000,5000))
                for i in order:
                    self.store.commit(*jobs[i])
                active = self.store.active(OWNER)
                self.assertEqual([r["source"] for r in active], [jobs[2][0]["target"]])
                self.store.retire(OWNER, active[0]["_id"])
                reopened = Store(self.store.history)
                for job in reversed(jobs):
                    reopened.commit(*job)
                self.assertFalse(reopened.active(OWNER))

    def test_legacy_replaced_record_uses_successor_time(self):
        jobs = self.queued((2000,3000,4000))
        self.store.commit(*jobs[0])
        self.store.commit(*jobs[1])
        self.store.records.update_one({"status":"replaced"}, {"$unset":{"source_cutoff":""}})
        Store(self.store.history).commit(*jobs[2])
        self.assertEqual([r["source"] for r in self.store.active(OWNER)], [jobs[2][0]["target"]])

    def test_maintenance_skips_invalid_batch(self):
        for i in range(21):
            row = self.store.build(OWNER, "buying_pref", "打印机预算2000", f"before-{i}")
            nxt = self.store.build(OWNER, "buying_pref", "打印机预算3000", f"after-{i}")
            row.update(status="replaced", successor=nxt, replaced_by=nxt["_id"] if i==20 else "wrong")
            self.store.insert(row)
        for _ in range(2):
            self.store.maintain()
        self.assertEqual([r["_id"] for r in self.store.active(OWNER)], [nxt["_id"]])
        self.assertEqual(self.store.records.count_documents({"successor":{"$exists":True}}), 20)

    def test_invalid_successor_fails_closed(self):
        self.add("打印机预算6000", scope=OTHER)
        for case in ("scope", "id", "missing"):
            with self.subTest(case=case):
                self.store.records.delete_many({"scope":OWNER})
                jobs = self.queued((2000,3000,4000))
                self.store.commit(*jobs[0])
                self.store.commit(*jobs[1])
                successor = self.store.records.find_one_and_delete({"scope":OWNER,"status":"active"})
                if case == "scope":
                    successor["scope"] = OTHER
                if case == "id":
                    successor["_id"] = "wrong"
                change = {"$unset":{"source_cutoff":""}}
                if case != "missing":
                    change["$set"] = {"successor":successor}
                self.store.records.update_one({"scope":OWNER,"status":"replaced"}, change)
                before = list(self.store.records.find())
                reopened = Store(self.store.history)
                if case == "missing":
                    reopened.commit(*jobs[2])
                else:
                    with self.assertRaises(Conflict):
                        reopened.commit(*jobs[2])
                    with self.assertRaises(Conflict):
                        reopened.materialize(self.store.records.find_one({"scope":OWNER}))
                self.assertEqual(list(self.store.records.find()), before)

    def test_repeat_value_and_manual_correction(self):
        jobs = self.queued((2000,3000,2000,5000))
        for i in (0,2,1):
            self.store.commit(*jobs[i])
        active = self.store.active(OWNER)
        self.assertEqual(len(active), 1)
        self.assertEqual(set(active[0]["sources"]), {jobs[i][0]["target"] for i in (0,2)})
        manual = self.store.edit(OWNER, active[0]["_id"], "打印机预算8000")
        self.store.commit(*jobs[3])
        self.assertEqual([r["_id"] for r in self.store.active(OWNER)], [manual["_id"]])

    def test_worker_replay(self):
        old=self.add("打印机预算2000",legacy=True)
        ts=int((time.time()+1)*1000)
        for seq,n in ((1,4000),(0,3000),(1,4000)):
            event={"_id":str(seq),"target":str(seq),"scope":OWNER}
            self.store.history.insert_many([
                {"role":"user","session_id":"s","query_id":str(seq),"ts":ts+seq},
                {"role":"assistant","session_id":"s","query_id":str(seq),"memory_scope":OWNER,"memory_outbox":event}])
            self.store.commit(event,[("buying_pref",f"打印机预算{n}")])
        self.assertEqual([x["fact_text"] for x in self.store.active(OWNER)],["打印机预算4000"])
        self.assertEqual(self.store.records.find_one({"_id":old["_id"]})["status"],"replaced")

    def test_reference(self):
        a,b,c = "华为擎云 HM740","联想至像 CS407","联想至像 Z1"
        known = [("我在用"+a,True),("我们办公室在用"+b,True)]
        query="我们办公室那台打印机怎么装纸？"
        self.assertEqual(choose(query,["打印机"],[a,b,c],known),("owned",[b]))
        self.assertEqual(choose("我之前那台电脑怎么开机？",[],[a,b,c],known),("owned",[a]))
        for rows in (known+[("我买了"+c,True)],[(known[1][0],False)]):
            self.assertEqual(choose(query,[],[a,b,c],rows),("ask",[]))
        self.assertEqual(choose("我们办公室那台华为打印机怎么装纸？",[],[a,b,c],known),("ask",[]))
        self.assertIsNone(lookup.select("打印机有什么要求？",[]))

    async def test_review(self):
        for i in range(24):
            self.store.history.insert_many([
                dict(role="user",session_id="s",query_id=str(i),text=f"话题{i+1}。",ts=i*10,item_names=["电脑A"]),
                dict(role="assistant",session_id="s",query_id=str(i),text="机器答复",ts=i*10+1)])
        for q,n in (("第一次问了什么",1),("我第一句说的是什么？",1),("我第十二次问了什么",12),
                    ("我第一个问题是什么",1),("上一个问题是什么",24),
                    ("我第 3 条说了什么",3),("上一句说了什么？",24)):
            self.assertIn(f"话题{n}。",(await self.turn(q))["answer"])
        self.assertIn("电脑A",(await self.turn("我们聊过哪些商品？"))["answer"])
        self.assertIn("话题24",(await self.turn("总结一下这次对话"))["answer"])
        self.assertIn("没有",(await self.turn("第25次问了什么"))["answer"])
        self.assertIn("没有",review.answer(self.store,OTHER,"s","x",1))
        self.assertIn("没有",review.answer(self.store,OWNER,"t","x",1))
        self.assertNotIn("话题24",review.answer(self.store,OWNER,"s","23",-1))
        self.mem.engine.recall.assert_not_called()
        self.store.history.delete_many({"session_id":"s"})
        self.assertIn("没有",(await self.turn("第一次问了什么"))["answer"])

    async def test_review_invalidation(self):
        row=self.add("打印机预算3000",source="old")
        self.add("我喜欢双面打印",source="old")
        self.store.history.insert_one(dict(role="user",session_id="s",query_id="old",ts=1,
                text="打印机预算3000，我喜欢双面打印，电话13800000000"))
        self.store.retire(OWNER,row["_id"])
        q=await self.turn("我第一次问了什么")
        self.assertIn("双面",q["answer"])
        self.assertNotIn("3000",q["answer"])
        self.assertNotIn("138",q["answer"])
        self.assertFalse(q["memory_extract"])

    async def test_private_lookup(self):
        self.add("打印机预算3000")
        self.assertNotIn("3000",(await self.turn("我的电脑预算是多少"))["answer"])
        self.assertNotIn("3000",(await self.turn("打印机的售价是多少？"))["answer"])
        self.assertIsNone(review.intent("显示器第一次开机需要做什么？"))


if __name__ == "__main__":
    unittest.main()
