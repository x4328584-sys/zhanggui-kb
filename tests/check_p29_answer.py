"""P29 回答三项开关的无网络回归。"""
import json
from dataclasses import replace
import logging
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parent))
from check_p28_answer import doc,prompt
from app.query_process.agent.nodes import node_answer_output as answer
from app.query_process.agent.prompts.answer_gap import GAP_ONLY, COMBINED_READING, COMBINED_SUPPORT
from app.query_process.agent.prompts.answer_steps import STEP_RULES
from app.query_process.tuning import PROFILES,use_query_profile
from kb.eval.manual_audit.phase29_answer_gap import split_grade
from kb.query_process.context import QueryContext


TABLE=("<TABLE class='read'><thead><tr><th>项目</th><th>工况</th><th>指标</th></tr></thead>"
       "<tbody><tr><td rowspan='2'>电源<td>运行<td><b>20</b> W"
       "<tr><td>待机<td>5 W</tr>"
       "<tr><td rowspan=2>尺寸<td>宽<br>10 cm<tr><td>高 8 cm</tr></tbody></TABLE>")


class PromptTests(unittest.TestCase):
    def test_combined_only(self):
        docs=[doc(2),doc(1),doc(9,text=TABLE)]
        for mode in ("p28-answer","p29-steps","p29-gap","p29-table"):
            text,_=prompt(docs,mode)
            self.assertNotIn(COMBINED_READING,text)
            self.assertNotIn(COMBINED_SUPPORT,text)
            self.assertIn("rowspan",text)
        for gap,table,steps in ((True,True,False),(True,False,True),(False,True,True),(True,True,True)):
            override=replace(PROFILES["p28-answer"],gap_only=gap,table_kv=table,adjacent_steps=steps)
            with patch.dict(PROFILES,{"test-combined":override}):
                text,payload=prompt(docs,"test-combined")
            self.assertIn(COMBINED_READING,text)
            self.assertNotIn("rowspan",text)
            self.assertNotIn("文档按相关性排列",text)
            self.assertEqual(COMBINED_SUPPORT in text,gap)
            self.assertEqual(GAP_ONLY in text,gap)
            self.assertEqual(STEP_RULES in text,steps)
            self.assertEqual(payload["documents"][0]["number"],2 if steps else 1)
            self.assertEqual(payload["documents"][2]["text"]!=TABLE,table)

    def test_isolated_profiles(self):
        docs=[doc(2),doc(1),doc(9,text=TABLE)]
        reference,base=prompt(docs,"p28-answer")
        for mode in ("baseline","p26-subject","p27-manual","p28-answer","p28-combined"):
            system,payload=prompt(docs,mode)
            self.assertNotIn(GAP_ONLY,system)
            self.assertNotIn(STEP_RULES,system)
            self.assertEqual(payload["documents"][2]["text"],TABLE)
            self.assertEqual([r["number"] for r in payload["documents"]],[1,2,3])
        gap,plain=prompt(docs,"p29-gap")
        self.assertEqual(gap,reference+GAP_ONLY)
        self.assertEqual(plain,base)
        tables,formatted=prompt(docs,"p29-table")
        self.assertEqual(tables,reference)
        self.assertEqual(formatted["documents"][:2],base["documents"][:2])
        self.assertNotEqual(formatted["documents"][2]["text"],TABLE)
        steps,ordered=prompt(docs,"p29-steps")
        self.assertIn(STEP_RULES,steps)
        self.assertNotIn(GAP_ONLY,steps)
        self.assertEqual(ordered["documents"],[base["documents"][1],
                         dict(base["documents"][0],continues_from="[2]"),base["documents"][2]])
        web=[doc(1,text=TABLE,source_type="web")]
        self.assertEqual(prompt(web,"p29-gap"),prompt(web,"p28-answer"))

    def test_tables(self):
        with self.assertLogs("zhanggui",level="INFO") as logs:
            _,result=prompt([doc(text=TABLE)],"p29-table")
        view=result["documents"][0]["text"]
        self.assertLessEqual(len(view),len(TABLE))
        self.assertIn("项目=电源 | 工况=运行 | 指标=20 W",view)
        self.assertIn("项目=电源 | 工况=待机 | 指标=5 W",view)
        self.assertIn("尺寸：宽 10 cm",view)
        self.assertIn("尺寸：高 8 cm",view)
        self.assertNotIn("工况=高",view)
        self.assertNotIn("待机",str(logs.output))

    def test_unsafe_tables(self):
        raw='<table><tr><td rowspan="2">甲</td><td>宽</td></tr><tr><td>高</td></tr></table>'
        for bad in [raw[:-3],raw.replace('"2"','"0"'),raw.replace('"2"','"30"'),
                    raw.replace('"2"','"2" ROWSPAN="3"'),raw.replace("甲","甲"*200),
                    raw.replace("高","<table><tr><td>乙</td></tr></table>"),
                    raw.replace("高","<img alt='标签'>"),raw.replace("高","<sup>2</sub>"),
                    raw.replace("宽",'<a href="https://example.invalid/test">说明</a>')]:
            view=prompt([doc(text=bad)],"p29-table")[1]["documents"][0]["text"]
            self.assertEqual(view,bad)

    def test_partial_table(self):
        body=('<table><tr><td rowspan="2">一</td><td>二</td></tr><tr><td>三</td><td>四</td></tr>'
              '<tr><td rowspan="2">五</td><td>六</td></tr><tr><td>七</td></tr></table>')
        view=prompt([doc(text=body)],"p29-table")[1]["documents"][0]["text"]
        self.assertIn("原行 一 | 二\n原行 三 | 四",view)
        self.assertIn("五：七",view)

    def test_headerless_and_spanning_tables(self):
        raw=('<table><tr><td>额定电压</td><td>220 V</td></tr>'
             '<tr><td>工作温度</td><td>0~40℃</td></tr>'
             '<tr><td>面积</td><td>12 mm<sup>2</sup> | H<sub>2</sub>O</td></tr></table>')
        view=prompt([doc(text=raw)],"p29-table")[1]["documents"][0]["text"]
        self.assertIn("额定电压：220 V\n工作温度：0~40℃",view)
        self.assertIn("面积：12 mm^(2) ｜ H_(2)O",view)
        raw=('<table><tr><td>项目</td><td>条件</td><td>数值</td></tr>'
             '<tr><td colspan="3">电气参数</td></tr>'
             '<tr><td>功率</td><td>运行中</td><td>65 W</td></tr></table>')
        view=prompt([doc(text=raw)],"p29-table")[1]["documents"][0]["text"]
        self.assertIn("【分组：电气参数】\n项目=功率 | 条件=运行中 | 数值=65 W",view)

    def test_section_and_continuation(self):
        docs=[doc(2),doc(4,text="其他"),doc(1)]
        for part in docs:
            part["metadata"]["headings"]=["安装","底座"]
        rows=prompt(docs,"p29-steps")[1]["documents"]
        self.assertEqual([r.get("section") for r in rows],["安装 > 底座","安装 > 底座",None])
        self.assertEqual([r.get("continues_from") for r in rows],[None,"[3]",None])

    def test_chain_order_and_isolation(self):
        docs=[doc(2),doc(8,text="无关"),doc(1),doc(3)]
        system,payload=prompt(docs,"p29-steps")
        self.assertIn(STEP_RULES,system)
        self.assertEqual([(r["citation_marker"],r["evidence_id"]) for r in payload["documents"]],
                         [("[3]","local:1"),("[1]","local:2"),("[4]","local:3"),("[2]","local:8")])
        for field in (dict(import_version="0"*32),dict(item_name="B"),dict(context_truncated=True),
                      dict(covered_subquery_ids=["q1"]),dict(text="1. 另起流程")):
            docs=[doc(2,**field),doc(1)]
            self.assertEqual(prompt(docs,"p28-answer"),prompt(docs,"p29-steps"))
        table="<table><tr><td>甲</td><td>乙</td></tr></table>"
        docs=[doc(2,table),doc(1,table)]
        self.assertEqual(prompt(docs,"p28-answer"),prompt(docs,"p29-steps"))

    def test_subquery_mapping(self):
        docs=[doc(2,covered_subquery_ids=["q1"]),doc(9,covered_subquery_ids=["q2"]),
              doc(1,covered_subquery_ids=["q1"])]
        plan=dict(mode="parallel",subqueries=[dict(id=k,query="方法") for k in ("q1","q2")])
        result={k:dict(status="complete") for k in ("q1","q2")}
        _,view=prompt(docs,"p29-steps",query_plan=plan,subquery_results=result)
        self.assertEqual([r["number"] for r in view["documents"]],[3,1,2])
        self.assertEqual([q["evidence_numbers"] for q in view["subquestions"]],[[1,3],[2]])

    def test_partial_grading(self):
        c=dict(item="机型甲",gold=2,unit="w",value="80")
        yes,no="80 W [2]","未说明。"
        self.assertTrue(split_grade(c,f"甲：{yes}\n乙：{no}",2,True)["passed"])
        self.assertTrue(split_grade(c,f"甲：{no}\n乙：{yes}",2,False)["passed"])
        for value in [f"甲：{yes}\n乙：{no}另有5W",f"甲：{yes}\n乙：{yes}",f"甲：{no}\n乙：{no}",
                      f"甲：80 W [1]\n乙：{no}",f"{yes}\n{no}",f"甲：{yes}\n甲：{no}"]:
            self.assertFalse(split_grade(c,value,2,True)["passed"])


class StreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_one_stream(self):
        docs=[doc(2),doc(1)]
        state=dict(original_query="如何使用？",item_names=["机型 A"],is_stream=True)
        parts=[]
        async def emit(event,data):
            if event=="delta":
                parts.append(data["text"])
        async def generate(messages, *, is_stream,emit_delta):
            self.assertTrue(is_stream)
            self.assertEqual([r["number"] for r in json.loads(messages[1]["content"])["documents"]],[2,1])
            await emit_delta("先开机[2]。")
            await emit_delta("再操作[1]。")
            return "先开机[2]。再操作[1]。"
        context=QueryContext(emit=emit,history_store=None,defer_answer_persistence=True)
        with use_query_profile("p29-steps"),patch.object(answer,"select_answer_documents",return_value=docs), \
                patch.object(answer,"generate_answer",side_effect=generate) as llm:
            response=await answer.node_answer_output(state,SimpleNamespace(context=context))
        self.assertEqual(llm.await_count,1)
        self.assertEqual("".join(parts),response["answer"])
        self.assertEqual([r["evidence_id"] for r in response["answer_citations"]],["local:2","local:1"])
        self.assertFalse(response["history_assistant_saved"])


if __name__=="__main__":
    logging.basicConfig(level=logging.ERROR)
    unittest.main()
