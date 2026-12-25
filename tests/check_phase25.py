"""离线验证融合、答复计分、时间边界与冻结规则。不会读取新留出集明细。"""
import asyncio
from copy import deepcopy
import logging
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from app.query_process.branch_fusion import fuse_hits
from app.query_process.dialogue.alignment import unique_model_name
from app.query_process.agent.nodes.node_answer_output import build_answer_prompt
from app.query_process.agent.nodes.node_search_embedding import search_encoded
from app.query_process.tuning import current_query_tuning, use_query_profile
from kb.eval.phase25 import accept
from kb.eval.phase25.answers import aggregate, judge
from kb.eval.phase25.headings import enhanced
from kb.eval.phase25.runtime import breakdown, summarize
from kb.eval.phase25.common import targets


def hits(*keys):
    return [dict(pk=i,distance=0.7,entity={"item_name":"甲","content":"原文"}) for i in keys]


class FusionTests(unittest.TestCase):
    def test_explicit_confirmation_requires_complete_unique_model(self):
        choices = ["甲 Q-456", "甲 Q-456X"]
        self.assertEqual(unique_model_name("q456","Q-456 怎么装",choices),"甲 Q-456")
        self.assertIsNone(unique_model_name("Q-456","Q-456X 怎么装",choices))
        self.assertIsNone(unique_model_name("Q-456","Q-456",choices+["乙 Q-456"]))
        self.assertIsNone(unique_model_name("乙 Q-456","乙 Q-456",choices))
        self.assertIsNone(unique_model_name("Q-456","我刚才的型号",choices))
        self.assertIsNone(unique_model_name("B3","B3",["平板 B3"]))

    def test_protect_replaces_tail_once(self):
        data = hits(1,2,4),hits(5,2,4),hits(2,3,1,4)
        orig = deepcopy(data)
        rows = fuse_hits(*data,4,"protect1")
        self.assertEqual([r["id"] for r in rows],[2,3,1,5])
        self.assertEqual(data,orig)
        self.assertEqual(fuse_hits(*data,4,"weighted"),orig[2])

    def test_equal_ranks_dedupe_and_fallback(self):
        data = hits(1,2),hits(2,1),[]
        self.assertEqual([r["pk"] for r in fuse_hits(*data,8,"rank")],[1,2])
        self.assertEqual(fuse_hits([],[],[],5,"rank"),[])
        raw = [dict(id=2,distance=0.3),dict(id=2,distance=0.3)]
        self.assertEqual(len(fuse_hits(raw,raw,raw,8,"protect2")),1)
        with self.assertRaises(ValueError):
            fuse_hits(*data,0,"protect2")

    def test_does_not_change_original_profiles(self):
        with use_query_profile("baseline"):
            self.assertIsNone(current_query_tuning())
            with use_query_profile("p25-50x8"):
                t = current_query_tuning()
                self.assertEqual(t.candidate_limits,(50,25))
                self.assertFalse(t.check_units)
                self.assertTrue(t.strict_support)
                self.assertEqual(t.rrf_top_k,10)
            self.assertIsNone(current_query_tuning())
        with use_query_profile("p2-guard5"):
            self.assertTrue(current_query_tuning().check_units)
            self.assertFalse(current_query_tuning().strict_support)

    def test_narrow_scope_is_preserved(self):
        from types import SimpleNamespace
        setting = SimpleNamespace(milvus_chunk_collection="demo",timeout=10)
        out = [[dict(id=3,distance=.3,entity=dict(file_title="测试",item_name="乙",content="正文"))]]
        with patch("app.query_process.branch_fusion.branch_search",return_value=out) as fn, \
                use_query_profile("p25-protect1"), self.assertRaises(ValueError):
            search_encoded(None,setting,["甲"],[1.,0.],{2:.1},"IP")
        self.assertTrue(all(r.expr for r in fn.call_args.args[2]))


class Evidence(unittest.TestCase):
    def test_headings_only_add_missing_titles(self):
        r = {"item_name":"甲","content":"安装\n图示","metadata":{"heading_path":[
            {"title":"甲"},{"title":"入门"},{"title":"入门"},{"title":"安装"}]}}
        self.assertEqual(enhanced(r),"甲\n入门\n安装\n图示")

    def test_control_only_changes_system_prompt(self):
        state={"original_query":"如何使用","chat_history":[]}
        with use_query_profile("p25-no-units"):
            a=build_answer_prompt(state,[])
        with use_query_profile("p25-support"):
            b=build_answer_prompt(state,[])
        self.assertEqual(a[1:],b[1:])
        self.assertNotEqual(a[0],b[0])

    def test_no_documents_do_not_count_as_model_refusal(self):
        r=asyncio.run(judge({},{"answer":"未找到","context_chunks":[],
                                "answer_status":"insufficient_evidence"}))
        stats=aggregate([dict(positive=False,**r)])
        self.assertEqual(stats["correct_abstention"],1)
        self.assertIsNone(stats["model_abstention"])

    def test_invalid_marker_defeats_judge(self):
        data={"answer":"结论[9]","answer_status":"generated",
              "context_chunks":[{"text":"结论"}]}
        with patch("kb.eval.phase25.answers.structured",return_value=dict(
                abstain=False, unsupported=False, complete=True,citations=True)):
            grade=asyncio.run(judge({"question":"测试","evidence":[]},data))
        self.assertFalse(grade["citations"])

    def test_real_prompt_not_candidate_pool(self):
        case={"evidence":[dict(item_name="甲",source_chunk_id="o")]}
        gold={1:("甲","o")}
        answer=dict(context_chunks=[],rrf_chunks=[{"pk":1}],item_names=["甲"])
        self.assertEqual(accept.measure_sources(case,answer,gold)["recall"],0)
        answer["context_chunks"]=[{"pk":9},{"pk":1}]
        result=accept.measure_sources(case,answer,gold)
        self.assertEqual((result["recall"],result["mrr"]),(1,.5))


class Acceptance(unittest.TestCase):
    def test_ttft_uses_correct_call_and_wall_clock(self):
        trace=dict(qwen=[(1,3),(10,15)],first_token=[(10.5,10.5)],first_delta=[(11,11)],
                   node_search_embedding=[(4,6)],node_search_embedding_hyde=[(4,8)],
                   lock_wait=[(4,4.5),(7,7.5)])
        result=breakdown(trace,0,16)
        self.assertEqual(result["model_ttft"],500)
        self.assertEqual(result["branch_wall"],4000)
        self.assertEqual(result["user_first_delta"],11000)
        self.assertEqual(result["lock_wait"],1000)
        self.assertEqual(summarize([result,{"total":900}])["model_ttft"]["n"],1)

    def test_unscoped_uses_reference_to_ensure_no_overlap(self):
        self.assertEqual(targets([{"item_names":[],"evidence":[{"item_name":"甲"}]}]),{"甲"})

    def test_freeze_rejects_changed_digest(self):
        frozen=dict(profile="p25-50x8",manifest="old")
        with patch.object(accept,"get",return_value=frozen),patch.object(accept,"signature",
                return_value=dict(frozen,manifest="new")),self.assertRaises(ValueError):
            accept.check_lock()


if __name__=="__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
