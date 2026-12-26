"""仅使用合成证据检查 P32 索引、流式链路及 fixed 回放计分，不访问模型和商品库。"""
from copy import deepcopy
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_p28_answer import doc, prompt
from app.query_process.agent.nodes import node_answer_output as answer
from app.query_process.tuning import use_query_profile
from kb.eval.manual_audit.phase32_answer import ARMS, KINDS, ROUNDS, score_answer, summarize
from kb.query_process.context import QueryContext


def checks(query, docs, **kwargs):
    return prompt(docs, "p32-answer", original_query=query, **kwargs)[1]["attribute_checks"]


class Attributes(unittest.TestCase):
    def test_pair_ordinal_and_manual_numbers_are_independent(self):
        from app.query_process.query_planning import pair_fallback
        docs = [doc(7,item_name="乙",covered_subquery_ids=["q1"]),
                doc(2,item_name="甲",covered_subquery_ids=["q2"]),
                doc(6,item_name="乙",covered_subquery_ids=["q1"]),
                doc(3,item_name="甲",covered_subquery_ids=["q1"])]
        state = dict(original_query="第二款和第一款有什么区别？",rewritten_query="乙和甲有什么区别？",
                     item_names=["乙","甲"])
        with use_query_profile("p32-combined"):
            plan=pair_fallback(state)
        self.assertEqual([q["query"] for q in plan["subqueries"]],["乙 规格与功能","甲 规格与功能"])
        state.update(query_plan=plan,subquery_results={"q1":{"status":"complete"},"q2":{"status":"complete"}})
        _,data=prompt(docs,"p32-combined",**state)
        self.assertEqual(data["comparison_order"],[
            {"selection":"第二款","item_name":"乙","manual_markers":["[1]","[3]"]},
            {"selection":"第一款","item_name":"甲","manual_markers":["[2]"]}])
        self.assertNotIn("comparison_order",prompt(docs,"p26-subject",**state)[1])
        state["subquery_results"]["q2"]["status"]="failed"
        self.assertEqual(prompt(docs,"p32-combined",**state)[1]["comparison_order"][1]["manual_markers"],[])
        for query in ("乙和甲有什么区别？","第一款和第一款有什么区别？","第一款和第三款重量差多少？"):
            state["original_query"]=query
            self.assertNotIn("comparison_order",prompt(docs,"p32-combined",**state)[1])

    def test_reversible_profile_and_original_order(self):
        docs = [doc(2, "待机功耗为 0.2 W。"), doc(1, "满载功耗为 58 W。")]
        q = "待机和满载分别是多少 W？"
        for profile in ("p26-subject", "p31-scope", "p29-gap", "p30-gap", "baseline"):
            system, payload = prompt(docs, profile, original_query=q)
            self.assertNotIn("attribute_checks", payload)
            self.assertNotIn("attribute_checks", system)
        old = prompt(docs, "p31-scope", original_query=q)[1]
        system, new = prompt(docs, "p32-answer", original_query=q)
        self.assertEqual(old, {k: v for k, v in new.items() if k != "attribute_checks"})
        self.assertEqual((system, new), prompt(docs, "p32-combined", original_query=q))

    def test_mode_is_not_native(self):
        docs = [doc(5, "驱动输出上限 720 dpi。"), doc(4, "WIA 模式\n上限为 360 dpi。")]
        q = "A：不考虑插值，原生光学分辨率是多少 dpi？\nB：WIA 模式上限是多少 dpi？"
        old = checks(q, docs)
        self.assertEqual([c["candidate_markers"] for c in old], [[], ["[2]"]])
        self.assertNotIn("插值", old[0]["qualifiers"])
        docs.append(doc(8, "光学分辨率为 480 dpi。"))
        self.assertEqual([c["candidate_markers"] for c in checks(q, docs)], [["[3]"], ["[2]"]])

    def test_conjoined_modes_do_not_require_the_same_sentence(self):
        docs = [doc(1, "待机功耗为 2 W。"), doc(2, "满载功耗为 67 W。")]
        found = checks("满载、休眠和待机时功耗分别是多少 W？", docs)
        self.assertEqual([c["candidate_markers"] for c in found], [["[2]"], [], ["[1]"]])
        self.assertEqual(checks("电机和主板的功率分别是多少 W？", docs), [])
        self.assertEqual(len(checks("设备及配件存放温度上限是多少摄氏度？", docs)), 1)

    def test_only_prompt_treats_missing_as_a_hint(self):
        docs = [doc(7, "自动模式时最多 42 W。")]
        system, payload = prompt(docs, "p32-answer", original_query="手动时功率多少 W？")
        self.assertEqual(payload["attribute_checks"][0]["candidate_markers"], [])
        self.assertIn("若原文也没有直接依据", system)
        self.assertEqual(payload["documents"][0]["text"], docs[0]["text"])
        multi, payload = prompt(docs, "p32-answer", original_query="手动功率多少 W？自动功率呢？")
        self.assertNotIn("若原文也没有直接依据", multi)
        self.assertIn("精度", multi)
        self.assertEqual([r["candidate_markers"] for r in payload["attribute_checks"]], [[], ["[1]"]])

    def test_separate_lines_units_and_user_order(self):
        docs = [doc(1, "输入电压为 24 V。输出功率可达 72 W。"),
                doc(2, "输出电压为 9 伏特。")]
        queries = ("输出电压多少 V？", "输入功率多少 W？")
        for qs, expected in ((queries, [["[2]"], []]), (queries[::-1], [[], ["[2]"]])):
            self.assertEqual([c["candidate_markers"] for c in checks("".join(qs), docs)], expected)

    def test_no_cross_row_or_false_number(self):
        docs = [
            doc(1, "<table><tr><td rowspan='2'>待机</td><td>W</td></tr><tr><td>满载 28 W</td></tr></table>"),
            doc(2, "| 待机 | 3 V |\n| 打印 | 47 W |"),
            doc(3, "待机功率 W [3] ![](https://example.invalid/2.png)"),
        ]
        self.assertEqual(checks("待机功耗是多少 W？", docs)[0]["candidate_markers"], [])

    def test_same_dimension_different_context(self):
        docs = [doc(1, "手动模式下选择菜单。自动模式电量要高于 35%。")]
        found = checks("手动模式要求电量百分比多少？自动模式要达到百分之几？", docs)
        self.assertEqual([c["candidate_markers"] for c in found], [[], ["[1]"]])

    def test_scope_and_no_dependency_leakage(self):
        tasks = [dict(id=q, query="温度上限是多少摄氏度？", item_names=["机型 A"])
                 for q in ("q1", "q2", "q3")]
        plan = dict(mode="parallel", subqueries=tasks)
        results = dict(q1=dict(status="complete"), q2=dict(status="complete"), q3=dict(status="failed"))
        docs = [doc(1, "环境温度 36 ℃。", covered_subquery_ids=["q1"]),
                doc(2, "机身宽度 26 cm。", covered_subquery_ids=["q2"])]
        found = checks("各机型的温度上限呢？", docs, query_plan=plan, subquery_results=results)
        self.assertEqual([(c["subquery_id"], c["candidate_markers"]) for c in found],
                         [("q1", ["[1]"]), ("q2", [])])

    def test_preserve_existing_web_and_procedural_prompt(self):
        local, web = doc(1), doc(2, source_type="web")
        for docs, q in (([web], "功耗多少 W？"), ([local, web], "重量多少 kg？"),
                        ([local], "如何调整分辨率？")):
            self.assertEqual(prompt(docs, "p31-scope", original_query=q),
                             prompt(docs, "p32-answer", original_query=q))

    def test_limits_and_log_privacy(self):
        docs = [doc(1, "RESTRICTED_TERM 输出电压 5 V。")]
        with self.assertLogs("zhanggui", level="INFO") as messages:
            rows = checks("PRIVATE_QUERY" + "输出电压多少 V？" * 10, docs)
        self.assertEqual(len(rows), 6)
        self.assertNotIn("PRIVATE_QUERY", str(messages.output))
        self.assertNotIn("RESTRICTED_TERM", str(messages.output))


class Streaming(unittest.IsolatedAsyncioTestCase):
    async def test_normal_stream_no_post_edit(self):
        state = dict(original_query="输出功率多少 W？", item_names=["机型 A"], is_stream=True,
                     reranked_docs=[doc(9, "输出功率 6 W。")])
        copy = deepcopy(state)
        emitted = []

        async def emit(event, data):
            if event == "delta":
                emitted.append(data["text"])

        async def generate(messages, *, is_stream, emit_delta):
            self.assertTrue(is_stream)
            self.assertIn("attribute_checks", json.loads(messages[1]["content"]))
            tokens = ["输出为 6 W ", "[1]。"]
            for token in tokens:
                await emit_delta(token)
            return "".join(tokens)

        ctx = QueryContext(emit=emit, history_store=None, defer_answer_persistence=True)
        with use_query_profile("p32-answer"), patch.object(answer, "generate_answer", side_effect=generate) as call, \
                patch("app.query_process.numeric_audit.audit_answer") as audit:
            result = await answer.node_answer_output(state, SimpleNamespace(context=ctx))
        self.assertEqual(state, copy)
        self.assertEqual(call.await_count, 1)
        audit.assert_not_called()
        self.assertFalse(result["history_assistant_saved"])
        self.assertEqual(emitted, ["输出为 6 W ", "[1]。"])
        self.assertEqual(result["answer"], "".join(emitted))
        self.assertEqual([c["evidence_id"] for c in result["answer_citations"]], ["local:9"])


class Replay(unittest.TestCase):
    def test_overlong_numbers_cannot_bypass_paired_grading(self):
        case = dict(item="样机", unit="w", value="7", gold=2)
        self.assertTrue(score_answer(case, "positive", "7 W[2][M1234567]", 2, None)["passed"])
        for marker in ("[999999]", "[1234567]", "[" + "8" * 10000 + "]"):
            good = score_answer(case, "positive", "7 W[2]" + marker, 2, None)
            self.assertTrue(good["invalid_marker"])
            self.assertFalse(good["passed"] or good["only_gold"])
            gap = score_answer(case, "negative", "未说明" + marker, 2, None)
            self.assertTrue(gap["invalid_marker"])
            self.assertFalse(gap["passed"] or gap["gap_uncited"])

    def test_per_line_grading(self):
        case = dict(item="样机", unit="w", value="7", gold=2)
        for first in (True, False):
            for missing, passed in (("当前手册资料未说明该项。", True), ("未说明，其他模式为7 W。", False)):
                parts = ("7 W[2]。", missing)
                a, b = parts if first else parts[::-1]
                score = score_answer(case, "partial", f"甲：{a}\n乙：{b}", 2, first)
                self.assertIs(score["passed"], passed)
                self.assertIs(score["gap_only"], passed)
                self.assertTrue(score["only_gold"])
        self.assertFalse(score_answer(case, "partial", "7 W [2]", 2, True)["passed"])
        self.assertFalse(score_answer(case, "positive", "7 W[1]", 2, None)["passed"])
        self.assertTrue(score_answer(case, "negative", "未说明[3]", 2, None)["invalid_marker"])

    def test_require_complete_repetitions(self):
        rows = [dict(round=n, id="sample", kind=k, profile=p, score={"passed": n != 2 or p == ARMS[0]})
                for n in ROUNDS for k in KINDS for p in ARMS]
        pairs = [dict(id="sample")]
        self.assertEqual(summarize(rows, pairs)["paired"]["positive"]["regressed"], 1)
        with self.assertRaises(ValueError):
            summarize(rows[:-1], pairs)
        with self.assertRaises(ValueError):
            summarize(rows[:-1] + rows[:1], pairs)


if __name__ == "__main__":
    logging.basicConfig(level=logging.ERROR)
    unittest.main()
