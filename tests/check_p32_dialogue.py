"""P32 隔离合成回归。Mongo 以 mongomock 代替，外部检索、意图与抽取均无网络调用。"""
from copy import deepcopy
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, main
from unittest.mock import AsyncMock, patch

import mongomock

from app.customer_memory.store import Store
from app.customer_memory.turn import handle
from app.query_process.dialogue import alignment, followup, subjects
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.query_planning import is_scoped_comparison
from app.query_process.tuning import use_query_profile
from app.recommendation import printers
from kb.query_process.node_item_name_confirm import node_item_name_confirm

SCOPE = "a"*64
OTHER = "b"*64
NAMES = ["模拟 A100", "模拟 B200"]
OFFICE = "我办公室有20个人，每个月打印3000页。"
DUPLEX = "需要支持双面打印。"
FOLLOW = "有什么推荐？"
COMPARE = "第二款和第一款有什么区别？"
WIFI = "那它支持无线吗？"


def confirmed(names):
    return [dict(name=n, entity_id=str(NAMES.index(n)), source="milvus", match_method="exact")
            for n in names]


class Directory(TestCase):
    def test_exact_only(self):
        registry = self.enterContext(patch("kb.milvus_versions.VersionRegistry")).return_value
        table = registry.transaction.return_value.__enter__.return_value
        table.execute.return_value = [(n,) for n in NAMES]
        self.enterContext(patch.object(alignment,"load_alignment_config",return_value=(object(),None)))
        self.enterContext(patch.object(alignment.milvus_client,"get_client"))
        self.enterContext(patch.object(alignment,"inspect_item_collection"))
        check = self.enterContext(patch.object(alignment,"query_item_entities"))
        self.assertEqual(subjects.verify_history_names(["过期型号"]),[])
        check.assert_not_called()
        for hits,capped in (([],False),(confirmed(NAMES),False),(confirmed(NAMES[:1]),True)):
            check.return_value = (hits,capped)
            self.assertEqual(subjects.verify_history_names(NAMES[:1]),[])
        check.side_effect = lambda client,cfg,name,method: (confirmed([name]),False)
        self.assertEqual(subjects.verify_history_names(NAMES),confirmed(NAMES))
        self.assertEqual({c.args[-1] for c in check.call_args_list},{"exact"})


class ProductFollowup(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(use_query_profile("p32-combined"))
        self.name = "模拟显示器 M100"
        self.other = "模拟显示器 M200"
        self.rows = {n: dict(name=n, entity_id=str(i), source="milvus", match_method="exact")
                     for i, n in enumerate((self.name, self.other))}
        self.snap = dict(version=1, revision=1, last_task_id="t1", last_intent="product_query",
                         confirmed_entities=[self.rows[self.name]], pending=None)
        self.verify = self.enterContext(patch.object(subjects, "verify_history_names",
                                                      side_effect=lambda names: [self.rows[n] for n in names]))
        self.intent = self.enterContext(patch("app.query_process.dialogue.understanding.understand_turn",
                                              side_effect=AssertionError("指代不应交给模型猜测")))
        self.runtime = SimpleNamespace(context=SimpleNamespace(history_store=None, allow_web_search=True))

    async def turn(self, query, *, snap=None, history=None):
        state = dict(original_query=query, task_id="t3" if snap and snap["last_task_id"] == "t2" else "t2",
                     dialogue_state=self.snap if snap is None else snap,
                     chat_history=history or [])
        before = deepcopy(state)
        result = await node_item_name_confirm(state, self.runtime)
        self.assertEqual(state, before)
        return result

    async def test_followup_and_local_scope(self):
        cases = (("请只查本地手册，不要联网查。它显示无信号时怎么处理？", "无信号"),
                 ("继续上面这台显示器的问题，如果 HDMI 接好后无信号，怎么排查？仅查本地知识库。", "HDMI"),
                 ("它怎么连接电脑？", "连接电脑"), ("那没有信号怎么办？", "没有信号"),
                 ("这台显示器支持什么接口？", "接口"), ("它怎么安装？", "安装"))
        for profile in ("p32-combined", "p33-local"):
            with use_query_profile(profile):
                for i, (q, topic) in enumerate(cases):
                    with self.subTest(profile=profile, index=i):
                        result = await self.turn(q)
                        self.assertEqual(result["item_names"], [self.name])
                        self.assertEqual(result["intent_status"], "clear")
                        self.assertIn(topic, result["rewritten_query"])
                        self.assertIn(self.name, result["rewritten_query"])
                        self.assertEqual(result["chat_history"], [])
                        if i < 2:
                            self.assertNotIn("web_search", result["retrieval_plan"]["enabled_directions"])
        self.assertEqual(self.verify.call_count, 2 * len(cases))
        self.assertIn("web_search", (await self.turn("它怎么安装？请联网查一下"))["retrieval_plan"]["enabled_directions"])

    async def test_local_scope_is_not_a_product_exclusion(self):
        registry = self.enterContext(patch("kb.milvus_versions.VersionRegistry")).return_value
        table = registry.transaction.return_value.__enter__.return_value
        table.execute.return_value = [(n,) for n in self.rows]
        self.enterContext(patch.object(alignment, "load_alignment_config", return_value=(object(), None)))
        self.enterContext(patch.object(subjects, "_exact_rows", side_effect=lambda _, ns: [self.rows[n] for n in ns]))
        self.intent.side_effect = None
        for name in (self.name, self.other):
            query = f"那{name}的 HDMI 显示无信号时怎么处理？不要联网查。"
            self.intent.return_value = dict(intent="product_query", operation="start", confidence=1,
                                            item_names=[name], rewritten_query=query, needs_clarification=False)
            result = await self.turn(query)
            self.assertEqual(result["item_names"], [name])
            self.assertNotIn("web_search", result["retrieval_plan"]["enabled_directions"])
        self.verify.assert_not_called()
        for query in ("不要联网的设备", "不要模拟显示器 M100", "不要联网查其他型号"):
            self.assertEqual(followup.subject_text(query), query)

    async def test_repeat_scope_uses_only_last_user_question(self):
        history = [dict(role="user", content=self.name+" 的 HDMI 接口如何连接电脑？请联网搜索。"),
                   dict(role="assistant", content="旧回复提到"+self.other)]
        result = await self.turn("不要联网，只查手册", history=history)
        self.assertEqual(result["item_names"], [self.name])
        self.assertIn("HDMI", result["rewritten_query"])
        self.assertNotIn(self.other, result["rewritten_query"])
        self.assertNotIn("联网", result["rewritten_query"])
        self.assertNotIn("web_search", result["retrieval_plan"]["enabled_directions"])
        for separator in ("？", "。", "，", "；", ",", ";"):
            with self.subTest(separator=separator):
                prior = [dict(role="user", content="它怎么安装"+separator+"请联网查一下。"), history[-1]]
                result = await self.turn("只查手册", history=prior)
                self.assertEqual(result["rewritten_query"], self.name+"怎么安装")
                self.assertNotIn("web_search", result["retrieval_plan"]["enabled_directions"])
        for data in ([], history[-1:], [dict(history[0], query_id="stale"), history[-1]],
                     [dict(role="user", content="它怎么安装，请联网查一下其他型号"), history[-1]],
                     [dict(role="user", content="它怎么安装？另一款呢？"), history[-1]],
                     [dict(role="user", content=self.other+" 怎么安装？"), history[-1]]):
            self.assertEqual((await self.turn("只查手册", history=data))["intent_status"], "needs_clarification")

    async def test_reference_boundaries(self):
        for q in ("换成另一款显示器呢？", "这台打印机支持什么接口？"):
            result = await self.turn(q)
            self.assertEqual(result["intent_status"], "needs_clarification")
            self.assertFalse(result["item_names"] or result["dialogue_state"]["confirmed_entities"])
        fresh = await self.turn("这台显示器支持什么接口？", snap={})
        self.assertEqual(fresh["intent_status"], "needs_clarification")
        for q in ("它和另一款有什么区别？", "它怎么连接另一台电脑？", "这台显示器和 M200 怎么连接？",
                  "它怎么连接电脑和打印机？", "我的显示器怎么安装？", "请推荐另一款显示器"):
            self.assertFalse(followup.applies(q, None))
        self.verify.side_effect = lambda _: []
        self.assertEqual((await self.turn("那没有信号怎么办？"))["intent_status"], "needs_clarification")

    async def test_local_only_survives_disambiguation(self):
        both = dict(self.snap, confirmed_entities=list(self.rows.values()))
        q = "不要联网，只查手册。它显示无信号怎么办？"
        ask = await self.turn(q, snap=both)
        self.assertEqual(ask["intent_status"], "needs_clarification")
        self.assertEqual(ask["dialogue_state"]["pending"]["question"], q)
        self.assertFalse(ask["item_names"])
        result = await self.turn("第二款", snap=ask["dialogue_state"])
        self.assertEqual(result["item_names"], [self.other])
        self.assertIn("无信号", result["rewritten_query"])
        self.assertNotIn("web_search", result["retrieval_plan"]["enabled_directions"])


class Dialogue32(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(use_query_profile("p32-dialogue"))
        self.store = Store(mongomock.MongoClient().db.history)
        self.mem = SimpleNamespace(store=self.store, engine=SimpleNamespace(recall=AsyncMock(return_value=[])))
        self.history, self.snap = [], {}
        fake = [dict(name=n, category="打印机", specs=[
            dict(features=["auto", "wired"], pk=i, title="合成手册", label="合成规格")])
            for i,n in enumerate(NAMES)]
        self.enterContext(patch.object(printers,"load_cards",return_value=fake))
        self.enterContext(patch.object(printers,"verified_cards",side_effect=lambda cards,cap: cards[:cap]))
        self.verify = self.enterContext(patch.object(subjects,"verify_history_names",side_effect=confirmed))
        self.enterContext(patch("app.query_process.dialogue.understanding.understand_turn",
                                side_effect=AssertionError("此处不应调用意图模型")))

    async def turn(self, question):
        history,snapshot = self.store.model_history(SCOPE, self.history, self.snap)
        task = f"turn-{len(self.history)//2+1}"
        inputs = dict(memory_scope=SCOPE, task_id=task, session_id="s", original_question=question,
                      dialogue_state=snapshot, chat_history=history)
        before = deepcopy(inputs)
        result = await handle(inputs, self.mem, process_dialogue_turn)
        self.assertEqual(inputs,before)
        self.snap = result["dialogue_state"]
        self.assertEqual(self.snap["last_task_id"],task)
        self.assertEqual(self.snap["version"],2)
        user = dict(query_id=task,session_id="s",role="user",text=question)
        reply = dict(query_id=task,session_id="s",role="assistant",text=result["answer"] or "以下仅模拟回答",
                     status="needs_clarification" if self.snap["pending"] else "completed",
                     item_names=result["item_names"],memory_scope=SCOPE,
                     memory_control=result["memory_control"],
                     memory_refs=[m["id"] for m in result["memory_context"]])
        self.store.history.insert_many([user,reply])
        self.history.extend([user,reply])
        return result

    def add(self, text, source, category="usage_env", scope=SCOPE):
        row = self.store.build(scope,category,text,source)
        self.store.insert(row)
        return row["_id"]

    async def list_products(self, *, written=False):
        self.assertTrue((await self.turn(OFFICE))["memory_extract"])
        self.assertTrue((await self.turn(DUPLEX))["memory_extract"])
        if written:
            self.add("我办公室有20个人","turn-1")
            self.add("每个月打印3000页","turn-1")
            self.add("需要支持双面打印","turn-2","buying_pref")
        result = await self.turn(FOLLOW)
        for feature in ("20 人共用", "3,000 页", "自动双面"):
            self.assertIn(feature,result["answer"])
        self.assertEqual(result["item_names"],NAMES)
        self.assertEqual(len(result["memory_context"]),3 if written else 0)
        self.assertFalse(self.snap["confirmed_entities"])
        self.assertIsNone(self.snap["pending"])
        return result

    async def test_full_conversation(self):
        await self.list_products()
        # 推荐正文完全不可解析。序号只依赖已保存的有序商品名。
        self.history[-1]["text"] = "合成列表"
        pair = await self.turn(COMPARE)
        self.assertTrue(is_scoped_comparison(pair))
        self.assertEqual(pair["item_names"],NAMES[::-1])
        self.assertIn("模拟 B200和模拟 A100",pair["rewritten_query"])
        self.assertEqual(pair["chat_history"],[])
        self.assertEqual([r["name"] for r in self.snap["confirmed_entities"]],NAMES)
        with self.assertLogs("zhanggui",level="INFO") as records:
            ask = await self.turn(WIFI)
        logs = "\n".join(records.output)
        self.assertIn("task=turn-5 branch=pronoun_ambiguous slot=item_names candidates=2 round=1",logs)
        for private in ("它支持无线", "模拟 A100", "3000", "办公室"):
            self.assertNotIn(private,logs)
        self.assertEqual(ask["intent_status"],"needs_clarification")
        self.assertFalse(ask["item_names"] or ask["confirmed_entities"])
        self.assertEqual([r["name"] for r in ask["entity_candidates"]],NAMES)
        self.assertIsNotNone(self.snap["pending"])
        final = await self.turn("第二款")
        self.assertEqual(final["item_names"],[NAMES[1]])
        self.assertIn("模拟 B200支持无线",final["rewritten_query"])
        self.assertNotIn(NAMES[0],final["rewritten_query"])
        self.assertFalse(final["memory_context"] or final["chat_history"])
        self.assertIsNone(self.snap["pending"])
        self.mem.engine.recall.assert_not_awaited()

    async def test_active_facts_and_invalidation(self):
        self.add("我办公室有77个人","other",scope=OTHER)
        rec = await self.list_products(written=True)
        self.assertNotIn("77",rec["answer"])
        retired = next(m for m in rec["memory_context"] if "3000" in m["text"])
        self.store.retire(SCOPE,retired["id"])
        prior,_ = self.store.model_history(SCOPE,self.history,self.snap)
        self.assertNotIn("3000",str(prior))
        self.assertNotIn("3,000",str(prior))
        self.assertNotIn("item_names",str(prior))
        failed = await self.turn(COMPARE)
        self.assertEqual(failed["intent_status"],"needs_clarification")
        self.assertFalse(failed["item_names"])
        self.verify.assert_not_called()

    async def test_active_ownership_does_not_resolve_ambiguous_pronoun(self):
        await self.list_products(written=True)
        await self.turn(COMPARE)
        old = self.add("我买过其他 C300","owned","owned_item")
        self.mem.engine.recall.return_value = [old]
        ask = await self.turn(WIFI)
        self.assertEqual(ask["intent_status"],"needs_clarification")
        self.assertFalse(ask["memory_context"])
        self.assertNotIn("C300",ask["answer"])
        self.assertEqual((await self.turn("1"))["item_names"],NAMES[:1])

    async def test_invalid_ordinal_and_stale_candidate(self):
        await self.list_products()
        result = await self.turn("第三款有无线吗？")
        self.assertEqual(result["intent_status"],"needs_clarification")
        self.assertFalse(result["item_names"])
        self.verify.assert_not_called()

    async def test_reverify_after_selection(self):
        await self.list_products()
        ask = await self.turn(WIFI)
        self.assertEqual(ask["intent_status"],"needs_clarification")
        self.verify.side_effect = lambda _: []
        result = await self.turn("第1款")
        self.assertEqual(result["intent_status"],"needs_clarification")
        self.assertFalse(result["confirmed_entities"] or result["entity_candidates"])

    async def test_delayed_commit_then_retirement(self):
        # 推荐时尚无记忆 ID，故推荐、比较和待确认问题均没有 memory_refs。
        await self.list_products()
        await self.turn(COMPARE)
        await self.turn(WIFI)
        late = self.add("每个月打印3000页","turn-1")
        self.store.retire(SCOPE,late)
        prior,snap = self.store.model_history(SCOPE,self.history,self.snap)
        self.assertNotIn("3000",str(prior))
        self.assertNotIn("3,000",str(prior))
        self.assertNotIn("模拟 A100",str(prior))
        self.assertIsNone(snap["pending"])
        self.assertEqual(snap["confirmed_entities"],[])
        self.assertIsNotNone(self.snap["pending"])

    async def test_missing_model_and_invalid_selection_trace(self):
        with self.assertLogs("zhanggui",level="INFO") as records:
            missing = await self.turn(WIFI)
        self.assertFalse(missing["item_names"])
        self.assertIn("branch=reference_missing","\n".join(records.output))
        self.assertFalse(missing["memory_context"])
        await self.list_products()
        await self.turn(WIFI)
        with self.assertLogs("zhanggui",level="INFO") as records:
            invalid = await self.turn("第9款")
        self.assertIn("branch=selection_invalid","\n".join(records.output))
        self.assertEqual(invalid["intent_status"],"needs_clarification")
        self.assertFalse(invalid["item_names"])
        final = await self.turn("第一款")
        self.assertEqual(final["item_names"],NAMES[:1])

    async def test_intent_trace(self):
        fallback = AsyncMock(return_value=dict(intent="product_query",operation="start",confidence=.1,
                            item_names=[],rewritten_query="绝不能记录的原句",needs_clarification=False))
        with self.assertLogs("zhanggui",level="INFO") as records:
            reply = await process_dialogue_turn("绝不能记录的原句",[],{},"trace-123",understand=fallback)
        self.assertEqual(reply["intent_status"],"needs_clarification")
        logs = "\n".join(records.output)
        self.assertIn("task=trace-123 branch=intent_low_confidence slot=question",logs)
        self.assertNotIn("绝不能记录的原句",logs)

    async def test_combined(self):
        with use_query_profile("p32-combined"):
            await self.list_products(written=True)
            self.assertEqual((await self.turn(COMPARE))["item_names"],NAMES[::-1])
            self.assertEqual((await self.turn(WIFI))["intent_status"],"needs_clarification")
            self.assertEqual((await self.turn("第2款"))["item_names"],NAMES[1:])

    async def test_no_text_or_cross_customer_inference(self):
        await self.list_products()
        other,_ = self.store.model_history(OTHER,self.history,self.snap)
        self.assertNotIn("item_names",str(other))
        self.history[-1].pop("item_names")
        result = await self.turn(COMPARE)
        self.assertEqual(result["intent_status"],"needs_clarification")
        self.verify.assert_not_called()

    async def test_missing_reference_record(self):
        rec = await self.list_products(written=True)
        doc = rec["memory_context"][0]["id"]
        self.store.records.delete_one({"_id":doc})
        prior,_ = self.store.model_history(SCOPE,self.history,self.snap)
        self.assertNotIn("item_names",str(prior))
        self.assertFalse((await self.turn(COMPARE))["item_names"])
        self.verify.assert_not_called()

    async def test_single_reference_and_current_selection(self):
        await self.list_products()
        first = await self.turn("第1款支持无线吗？")
        self.assertEqual(first["item_names"],NAMES[:1])
        next_ = await self.turn("那它支持扫描吗？")
        self.assertEqual(next_["item_names"],NAMES[:1])
        self.assertIn("支持扫描",next_["rewritten_query"])

    async def test_connection_followup_ignores_other_devices_and_old_answers(self):
        await self.list_products()
        await self.turn("第一款支持无线吗？")
        other = self.add("我买过其他 C300", "owned", "owned_item")
        self.mem.engine.recall.return_value = [other]
        self.mem.engine.recall.reset_mock()
        self.history[-1]["text"] = "旧回复中的其他型号不应成为主体"
        for question in ("它怎么连接电脑？", "不要联网，只查手册"):
            result = await self.turn(question)
            self.assertEqual(result["item_names"], NAMES[:1])
            self.assertIn("连接电脑", result["rewritten_query"])
            self.assertFalse(result["memory_context"] or result["chat_history"])
            self.assertFalse(result["memory_extract"])
        change = await self.turn("换成另一款打印机呢？")
        self.assertEqual(change["intent_status"], "needs_clarification")
        self.assertFalse(self.snap["confirmed_entities"] or change["item_names"])
        self.mem.engine.recall.assert_not_awaited()

    async def test_archive_boundary(self):
        self.assertEqual(printers.conditions("月印3000页")["volume"].value,(3000,"页"))
        hist = [{"role":"user","content":m} for m in (OFFICE,"推荐显示器",DUPLEX)]
        self.assertEqual(set(printers.recent_needs(hist)),{"auto"})
        self.assertFalse(printers.recent_needs([dict(role="assistant",content=OFFICE)]))
        self.assertFalse(printers.recent_needs([dict(role="user",content="它支持双面打印")]))
        self.assertFalse(followup.applies("第二款和另一台 A1020 有什么区别？",None))
        self.assertFalse(followup.applies("那它是华为的打印机吗？",None))
        self.assertFalse(followup.applies("第一步再选第二个菜单",None))
        self.assertFalse(followup.applies("我之前买过的那台支持无线吗？",None))

    async def test_isolated_profile(self):
        await self.list_products()
        with use_query_profile("p31-scope"):
            history,_ = self.store.model_history(SCOPE,self.history,self.snap)
            self.assertNotIn("item_names",str(history))
            self.assertNotIn("volume",printers.conditions("月印3000页"))
            self.assertNotIn("volume",printers.conditions("每个月打印3000页"))
            understood = AsyncMock(return_value=dict(intent="fallback",operation="reply",confidence=1,
                                   item_names=[],rewritten_query="",needs_clarification=False))
            await process_dialogue_turn(COMPARE,history,self.snap,"old",understand=understood)
            understood.assert_awaited_once()
            self.verify.assert_not_called()


if __name__ == "__main__":
    main(verbosity=2)
