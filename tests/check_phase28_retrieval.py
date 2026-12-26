"""P28 离线重排边界与评分副本测试。无模型、网络或持久化访问。"""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.query_process.agent.nodes import node_rerank as rank
from app.query_process import manual_ranking as strategy
from app.query_process.manual_metrics import observe
from app.query_process.tuning import use_query_profile
from kb.eval.manual_audit.phase28_blind import assess


ITEM = "测试机 A1"
QUERY = "如何进入扫描设置？"
CONFIG = SimpleNamespace(model_path="dummy",max_length=1024)


def local(index, body="某段说明", heading="扫描设置", **updates):
    row = dict(pk=index,chunk_id=index,content=body,text=body,item_name=ITEM,source="local",
               source_type="milvus",import_version="f"*32,file_title="手册",title="手册",
               metadata=dict(headings=["第一章",heading]))
    row.update(updates)
    return row


class TestCitationBounds(unittest.TestCase):
    def test_positive_and_gap_require_all_numbers_in_range(self):
        doc = local(1, body="按甲键", source_chunk_id="c1")
        version = doc["import_version"]
        catalog = {version: {1: doc}}
        case = dict(items=[ITEM], gold=[dict(pk=1, version=version, terms=["甲键"])],
                    checks=["按甲键"])
        missing = dict(items=[ITEM], gold=[], forbidden="小时")
        row = dict(answer_status="generated", item_names=[ITEM], context_chunks=[doc])
        correct = "按甲键[1][1][M1234567]"
        gap = "手册未说明[M1]"
        baseline = assess(case, dict(row, answer=correct), catalog)
        self.assertTrue(baseline["strict"] and baseline["valid_numbers"])
        self.assertEqual(baseline["count"], 1)
        self.assertTrue(assess(missing, dict(row, answer=gap), catalog)["gap_without_value"])
        for number in ("0", "2", "999999", "1000000", "９" * 7, "9" * 10000):
            with self.subTest(digits=len(number)):
                suffix = f"[{number}]" * 2
                positive = assess(case, dict(row, answer=correct + suffix), catalog)
                self.assertTrue(positive["invalid_marker"])
                self.assertEqual(positive["count"], 2)
                for field in ("strict", "valid_numbers", "all_sources_cited"):
                    self.assertFalse(positive[field])
                negative = assess(missing, dict(row, answer=gap + suffix), catalog)
                self.assertTrue(negative["invalid_marker"])
                self.assertFalse(negative["gap_without_value"])


class TestManualRerank(unittest.TestCase):
    def setUp(self):
        self.tok = self.enterContext(patch.object(strategy, "_tokenizer"))
        self.tok.return_value.encode.return_value = SimpleNamespace(ids=[1]*15)
        self.enterContext(patch.object(rank,"load_reranker_config",return_value=CONFIG))
        self.enterContext(use_query_profile("p28-retrieval"))

    def test_focus_only_single_confirmed_model(self):
        docs = [local(1),local(2)]
        for joiner in ["，"," : ","  ","。"]:
            self.assertEqual(strategy.scoring_query(ITEM+joiner+QUERY,docs,[ITEM]),QUERY)
        for tail in ["与 B2 有什么区别？","怎么和新款相比？","和其他机型比较",
                     "分别有几个接口？","是"+ITEM+"吗？","怎么用"]:
            q = ITEM+"，"+tail
            self.assertEqual(strategy.scoring_query(q,docs,[ITEM]),q)
        for names,extra in [([],[]),([ITEM,"B2"],[]),([ITEM],[local(3,item_name="B2")]),
                            ([ITEM],[local(3,source="web",source_type="web")])]:
            q = ITEM+"，"+QUERY
            self.assertEqual(strategy.scoring_query(q,docs+extra,names),q)
        q = "测试机，"+QUERY
        self.assertEqual(strategy.scoring_query(q,[local(3,item_name="测试机")],["测试机"]),q)

    def test_headings_require_exact_intent_and_clean_leaf(self):
        self.assertEqual(strategy.heading_pairs(QUERY,[local(1)],CONFIG),[(0,"手册\n扫描设置\n某段说明")])
        for row in (local(1,heading="第一章"),local(1,body="## 扫描设置\n操作"),
                    local(1,title="扫描设置"),local(1,metadata={}),local(1,metadata=None),
                    local(1,metadata={"headings":"扫描设置"}),local(1,source_type="web",source="web"),
                    local(1,heading="扫描"),local(1,heading="扫描\n设置")):
            self.assertFalse(strategy.heading_pairs(QUERY,[row],CONFIG))
        self.assertFalse(strategy.heading_pairs("如何连接网络？",[local(1)],CONFIG))

    def test_heading_budget_and_failure(self):
        self.assertEqual(len(strategy.heading_pairs(QUERY,[local(i) for i in range(8)],CONFIG)),3)
        self.tok.return_value.encode.return_value = SimpleNamespace(ids=[1]*1025)
        self.assertEqual(strategy.heading_pairs(QUERY,[local(1)],CONFIG),[])
        self.tok.side_effect = ValueError("private-input")
        with self.assertLogs("zhanggui",level="WARNING") as logged:
            self.assertEqual(strategy.heading_pairs(QUERY,[local(1)],CONFIG),[])
        self.assertNotIn("private-input",str(logged.output))

    def test_table_never_overtakes_strong_short_body(self):
        table = local(1,body="<table><tr><td>1</td></tr></table>",heading="规格")
        docs = [table,local(2,heading="操作"),local(3,heading="步骤")]
        original = deepcopy(docs)
        with patch("app.query_process.manual_tables.extra_pairs",return_value=[(0,"w1"),(0,"w2")]), \
             patch.object(rank,"score_pairs",return_value=[.14,.82,.46,.99,.7]), \
             observe("p28-retrieval") as meter:
            scored = rank.score_documents(QUERY,docs,CONFIG)
            self.assertEqual([r["doc"]["pk"] for r in rank.select_evidence(scored)],[2,1])
            self.assertLess(scored[1]["score"],.82)
            self.assertGreater(scored[1]["score"],.8)
            self.assertEqual(meter.values["raised"],1)
        self.assertEqual(original,docs)

    def test_anchor_scope_and_floor(self):
        t = local(1,body="<table>1</table>")
        for row in [local(2,item_name="B2"),local(2,import_version="a"*32),
                    local(2,source="web",source_type="web"),local(2,body="长"*1201),
                    local(2,body="<table>另一张表</table>")]:
            self.assertEqual(strategy.protect_prose([row,t],[.8,.1],[.8,.95],.7),[.8,.95])
        self.assertEqual(strategy.protect_prose([local(2),t],[.6,.1],[.6,.95],.7),[.6,.95])
        self.assertEqual(strategy.protect_prose([local(2),t],[.8,.84],[.8,.95],.7),[.8,.95])

    def test_profile_routing_and_output(self):
        state = dict(rrf_chunks=[local(1),local(2,heading="网络配置")],
                     rewritten_query=ITEM+"，"+QUERY,item_names=[ITEM])
        initial = deepcopy(state)
        for profile in ("p26-subject","p27-manual","p28-answer","p28-combined","p28-retrieval"):
            enhanced = profile in ("p28-combined","p28-retrieval")
            scores = [.17,.79,.88] if enhanced else [.17,.79]
            with self.subTest(profile=profile),use_query_profile(profile), \
                 patch.object(rank,"score_pairs",return_value=scores) as infer:
                result = rank.node_rerank(state)
                self.assertEqual(infer.call_args.args[0],QUERY if enhanced else state["rewritten_query"])
                self.assertEqual(len(infer.call_args.args[1]),len(scores))
                self.assertEqual([d["pk"] for d in result["reranked_docs"]],[1,2] if enhanced else [2])
                self.assertTrue(all(d["content"]=="某段说明" for d in result["reranked_docs"]))
                self.assertEqual(state,initial)

    def test_combined_view_alignment(self):
        docs = [local(1),local(2,heading="产品信息",body="<table>2</table>")]
        with patch("app.query_process.manual_tables.extra_pairs",return_value=[(1,"w")]), \
             patch.object(rank,"score_pairs",return_value=[.19,.12,.6,.78]) as infer:
            scored = rank.score_documents(QUERY,docs,CONFIG)
            self.assertEqual(infer.call_args.args[1][-2:],["w","手册\n扫描设置\n某段说明"])
            self.assertEqual([r["score"] for r in scored],[.78,.6])
            self.assertEqual([r["doc"]["pk"] for r in scored],[1,2])


if __name__=="__main__":
    unittest.main()
