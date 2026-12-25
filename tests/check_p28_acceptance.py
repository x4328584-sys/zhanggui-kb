"""本地验收边界，不调用远端接口或加载 GPU。"""
import asyncio
import json
from pathlib import Path
import sys
import unittest
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from app.query_process.tuning import PROFILES, use_query_profile, current_query_tuning
from kb.eval.manual_audit.phase28_run import (
    BASE,NEW,COMBINED,PROFILES as ARMS,aggregate,blind_grade,funnel,
)
from kb.eval.manual_audit.phase28_fixed import make_state,verify_docs
from kb.eval.manual_audit.phase28_report import review


class Methods(unittest.IsolatedAsyncioTestCase):
    async def test_isolation(self):
        async def trial(profile):
            with use_query_profile(profile):
                await asyncio.sleep(0)
                return await asyncio.to_thread(current_query_tuning)
        previous = current_query_tuning()
        names = [BASE,NEW,"p28-answer","p28-retrieval",COMBINED]
        arms = await asyncio.gather(*(trial(p) for p in names))
        self.assertEqual(arms[0],replace(PROFILES[NEW],manual_context=False,table_views=False))
        self.assertEqual(arms[2],replace(PROFILES[NEW],grounded_answer=True))
        self.assertEqual(arms[3],replace(PROFILES[NEW],manual_rerank=True))
        self.assertEqual(arms[4],replace(arms[3],grounded_answer=True))
        self.assertIs(previous,current_query_tuning())
        with self.assertRaises(ValueError):
            replace(arms[0],grounded_answer=1)
        with self.assertRaises(ValueError):
            replace(arms[0],manual_rerank=0)

    def test_blind_aggregates(self):
        hidden = "test-input-never-retained"
        def judge(*args):
            return dict(wrong=False,strict=True,key_phrases=True,all_sources_cited=True,
                        complete=True,private=hidden,source_valid=True)
        extra = blind_grade(judge,dict(gold=[{}]),{},None)
        self.assertNotIn(hidden,str(extra))
        rows = [dict(code=hidden,profile=p,positive=True,first_body_ms=i+1,**extra)
                for i,p in enumerate(ARMS)]
        rows += [dict(code="neg",profile=p,positive=False,asked=p==NEW,gap_without_value=True)
                 for p in ARMS]
        summary = aggregate(rows,2)
        self.assertEqual(summary[NEW]["gap_without_value"],0)
        self.assertEqual(summary[BASE]["gap_without_value"],1)
        self.assertEqual(summary[BASE]["strict"],1)
        self.assertNotIn(hidden,json.dumps(summary))
        self.assertNotIn("neg\"",json.dumps(summary))
        with self.assertRaises(ValueError):
            aggregate(rows[:-1],2)
        with self.assertRaises(ValueError):
            aggregate(rows[:-1]+[rows[0]],2)
        with self.assertRaises(ValueError):
            blind_grade(lambda *args:{"strict":1},{"gold":[{}]},None,None)

    def test_pairing_and_errors(self):
        rows = [dict(code="same",profile=p,positive=True,first_body_ms=30) for p in ARMS]
        rows[-1]["error"] = "ValueError"
        out = aggregate(rows,1)
        self.assertEqual(out[COMBINED]["errors"],1)
        self.assertEqual(out[BASE]["paired"]["first_body_ms"]["n"],0)

    def test_holdout_regression_is_not_hidden_by_development(self):
        stats = {p:dict(strict=10,complete=12,gap_without_value=4) for p in ARMS}
        dev = {**stats, COMBINED:dict(strict=14,complete=15,gap_without_value=4)}
        fixed = {NEW:dict(strict=12),"p28-answer":dict(strict=12)}
        self.assertEqual(review(stats,dev,{COMBINED:5},fixed),[])
        stats[COMBINED].update(strict=9,forbidden_value=1)
        self.assertCountEqual(review(stats,dev,{COMBINED:5},fixed),
                              ["blind_numeric_risk","blind_strict_below_default"])
        fixed["p28-answer"]["strict"]=11
        self.assertIn("fixed_answer_below_p27",review(stats,dev,{COMBINED:5},fixed))
        self.assertIn("memory_or_scope",review(stats,dev,{COMBINED:4},fixed))

    def test_tracing(self):
        hit,miss = {"source_chunk_id":"hit"},{"source_chunk_id":"miss"}
        row = funnel({"gold":[{"chunk":"hit"}]},dict(rrf_chunks=[miss,hit],
                     reranked_docs=[miss],context_chunks=[miss,hit]))
        self.assertEqual(row,dict(required=1,rrf_rank=[2],rerank_rank=[],context_rank=[2]))

    def test_subquery_scope(self):
        group = [dict(id=str(i),item=str(i),query="测试",version=str(i)) for i in (1,2)]
        frozen = {str(i):{NEW:dict(kept=[])} for i in (1,2)}
        catalog = {"1":{},"2":{}}
        with patch("kb.eval.manual_audit.phase28_fixed.restore",
                   side_effect=[[dict(rerank_score=.8)],[dict(rerank_score=.7)]]):
            state = make_state(group,frozen,catalog,"fixture")
        self.assertEqual([r["covered_subquery_ids"] for r in state["reranked_docs"]],[["q1"],["q2"]])
        with self.assertRaises(ValueError):
            verify_docs(group,frozen,catalog,[])


if __name__=="__main__":
    unittest.main()
