"""P31 合成用例，隔离真实数据库、模型及历史题。"""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.customer_memory.turn import handle
from app.query_process.agent.nodes.node_query_plan import node_query_plan
from app.query_process.dialogue.catalog_mentions import resolve_catalog
from app.query_process.dialogue.engine import process_dialogue_turn
from app.query_process.dialogue.scope_intent import needs_identification
from app.query_process.dialogue.state import validate_dialogue_state
from app.query_process.tuning import PROFILES, use_query_profile
from kb.eval.manual_audit.phase31_regression import topic_counts

A, B, SERIES = "Delta AX810", "Delta AX810s", "DT880/DT880W"
CATALOG = [A, B, SERIES]
UNKNOWN = "两个标签分别写着 AX810 和 AX810s，不确定手上这台是哪款。"
COMPARE = "AX810s 跟 AX810 的操作方法有什么区别？"


class Intent(unittest.IsolatedAsyncioTestCase):
    def test_isolated(self):
        self.assertEqual(PROFILES["p31-scope"], replace(PROFILES["p30-scope"], refine_scope=True))
        with self.assertRaises(ValueError):
            replace(PROFILES["p26-subject"], refine_scope=True)
        with use_query_profile("p30-scope"):
            self.assertFalse(needs_identification(UNKNOWN))
            self.assertEqual(resolve_catalog(UNKNOWN, [], CATALOG)[0], "manual_pair")
            self.assertEqual(resolve_catalog("不是想买新机。"+COMPARE, [], CATALOG)[0], "ask")

    def test_which_machine(self):
        with use_query_profile("p31-scope"):
            for q in [UNKNOWN, "DT880 和 DT880W，手里这台到底是哪台？",
                      "AX810和AX810s，应该查哪份手册？", "有两张标签，我没看清具体型号。"]:
                with self.subTest(q=q):
                    self.assertTrue(needs_identification(q))
                    self.assertEqual(resolve_catalog(q,[A],CATALOG), ("ask",[]))
            for q in ["AX810 和 AX810s 不知道哪台更轻？", "型号分别是 AX810 和 AX810s，哪个适合我？",
                      "DT880 和 DT880W 分别怎么加纸？", "这台打印机该用哪种模式？",
                      "AX810 和 AX810s，不确定哪个型号更节能。"]:
                self.assertFalse(needs_identification(q))

    def test_denial_applies_to_purchase_only(self):
        with use_query_profile("p31-scope"):
            for lead in ["不是想买新机。", "我并非要采购新设备，", "不是要买新机器；", "不打算换购，"]:
                self.assertEqual(resolve_catalog(lead+COMPARE, [A], CATALOG), ("manual_pair",[B,A]))
            for q in ["不是要买"+COMPARE, "不是新机器。"+COMPARE, "排除"+COMPARE,
                      "不是买新机。不要"+COMPARE, "不想买新机，戴尔 "+COMPARE,
                      "不是要采购。AX810 和 AX810s Pro 分别如何开机？",
                      "不是要采购。AX810 和 AX810s 分别怎么开机，另有 AX890？",
                      "AX810 已退货，和 AX810s 有什么区别？"]:
                with self.subTest(q=q):
                    self.assertEqual(resolve_catalog(q, [], CATALOG), ("ask",[]))

    async def test_no_history_or_guess(self):
        state = validate_dialogue_state({})
        state["confirmed_entities"] = [dict(entity_id="a",name=A,source="milvus")]
        before = deepcopy(state)
        llm = AsyncMock(side_effect=AssertionError("should not invoke intent LLM"))
        with use_query_profile("p31-scope"):
            res = await process_dialogue_turn(UNKNOWN,[{"role":"user","content":A}],state,"case-1",
                                              understand=llm, owned=[(A,True)])
            self.assertEqual(state,before)
            self.assertEqual(res["intent_status"],"needs_clarification")
            self.assertFalse(res["chat_history"] or res["item_names"] or res["answer_citations"])
            self.assertFalse(res["dialogue_state"]["confirmed_entities"])
            self.assertIn("铭牌",res["answer"])
            cancelled = await process_dialogue_turn("取消",[],res["dialogue_state"],"case-2",understand=llm)
            self.assertIsNone(cancelled["dialogue_state"]["pending"])
            llm.assert_not_awaited()

    async def test_memory_gate(self):
        memory = SimpleNamespace(store=Mock(), engine=SimpleNamespace(recall=AsyncMock()))
        state = dict(memory_scope="a"*64, task_id="test-10", original_query=UNKNOWN)
        with use_query_profile("p31-scope"), patch("app.customer_memory.turn.requirements.request") as select:
            result = await handle(state,memory,process_dialogue_turn)
            self.assertEqual(result["intent_status"],"needs_clarification")
            self.assertFalse(result["memory_context"] or result["memory_extract"] or result["item_names"])
            self.assertEqual(result["dialogue_state"]["pending"]["pending_type"], "product")
            select.assert_not_called()
            memory.engine.recall.assert_not_awaited()
            memory.store.active.assert_not_called()


class SharedManual(unittest.IsolatedAsyncioTestCase):
    async def test_topic_and_order(self):
        with use_query_profile("p31-scope"):
            for q, label, topic in [
                ("DT880W 与 DT880 的连接方式有什么区别？","DT880W","连接方式"),
                ("DT880 和 DT880W 分别如何安装？","DT880","如何安装"),
                ("DT880 和 DT880W 的对比度一样吗？","DT880","对比度"),
                ("DT880 和 DT880W 有什么区别？","DT880","有什么区别？"),
                ("在离线模式下，DT880 与 DT880W 的恢复步骤有何不同？","DT880","在离线模式下， 恢复步骤")]:
                state = dict(original_query=q,item_names=[SERIES])
                before = deepcopy(state)
                plan = (await node_query_plan(state))["query_plan"]
                self.assertEqual(state,before)
                self.assertEqual(plan["mode"],"parallel")
                left,right = plan["subqueries"]
                self.assertEqual(left["query"], label+" "+topic)
                self.assertNotEqual(left["query"],right["query"])
                for task in [left,right]:
                    self.assertEqual(task["item_names"],[SERIES])
                    self.assertFalse(task["use_web"] or task["use_hyde"])
            with patch.dict("os.environ",{"QUERY_PLAN_ENABLED":"0"}):
                self.assertEqual((await node_query_plan(state))["query_plan"]["mode"],"single")

    async def test_conditions_and_private_text(self):
        state = dict(original_query="设备在仓库，DT880 的重置键和 DT880W 的电源键分别在哪？",
                     item_names=[SERIES],memory_context=[{"text":"设备在仓库"}])
        with use_query_profile("p31-scope"):
            for sub in (await node_query_plan(state))["query_plan"]["subqueries"]:
                self.assertNotIn("仓库",sub["query"])
                self.assertIn("重置键",sub["query"])
                self.assertIn("电源键",sub["query"])

    def test_real_topic_evidence(self):
        target = dict(pk=123, item_name=SERIES, source_chunk_id="original", import_version="v1", content="示例操作")
        doc = dict(target, text="示例操作", covered_subquery_ids=["q1","q2"])
        result = dict(context_chunks=[doc], answer="操作[1]", subquery_results={
            sid:dict(status="complete",docs=[dict(doc)]) for sid in ("q1","q2")})
        self.assertEqual(topic_counts(result,target),
                         dict(source_hits=2,context_hits=2,both_hit=True,topic_cited=True))
        for altered in [dict(text="其他"),dict(pk=42),dict(import_version="v0"),dict(context_truncated=True),
                        dict(source_chunk_id="else"),dict(covered_subquery_ids=["q2"])]:
            self.assertFalse(topic_counts(dict(result,context_chunks=[dict(doc,**altered)]),target)["both_hit"])
        result["subquery_results"]["q1"]["docs"] = []
        self.assertEqual(topic_counts(result,target)["context_hits"],1)


if __name__ == "__main__":
    unittest.main()
