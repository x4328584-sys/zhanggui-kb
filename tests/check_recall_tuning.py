"""第一阶段离线回归。使用真实 Milvus 请求类型，替换远端检索和本地推理。"""
import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.query_process.agent.nodes import node_search_embedding as search
from app.query_process.agent.nodes.node_rrf import node_rrf
from app.query_process.agent.nodes.node_rerank import dynamic_top_k
from app.query_process.tuning import RECALL_PROFILES, current_query_tuning, recall_only, use_query_profile
from kb.eval.recall_sweep import profile_info, summarize
from kb.eval.retrieval_eval import options
from kb.eval.retrieval_metrics import score_stage
from kb.milvus_client import MilvusClientManager, build_hybrid_search_requests


def hit(n):
    return {"id": n,"distance": 1/n, "entity": {"pk": n,"source_chunk_id": str(n),
            "file_title": "示例","item_name":"测试型号","content":"测试资料"}}


class RecallSettings(unittest.TestCase):
    def test_request_limits_and_compatibility(self):
        for method in (build_hybrid_search_requests, MilvusClientManager(
                SimpleNamespace(embedding_backend="bge_m3", embedding_dimension=2)).build_hybrid_search_requests):
            for kwargs, expected in [({}, (5,5)), ({"limit":7}, (7,7)),
                                     ({"limit":8,"sparse_limit":20}, (8,20)),
                                     ({"limit":6,"dense_limit":25,"sparse_limit":15}, (25,15))]:
                reqs=method([1.,0.],{9:.4},expr='item_name == "test"',**kwargs)
                self.assertEqual(tuple(r.limit for r in reqs),expected)
                self.assertEqual([r.anns_field for r in reqs], ["dense","sparse"])
                self.assertTrue(all(r.expr == 'item_name == "test"' for r in reqs))
            for key in ("dense_limit","sparse_limit"):
                for invalid in (False, 0, -5, 2.3, 16385):
                    with self.assertRaises(ValueError):
                        method([1.,0.],{9:.4},**{key:invalid})

    def test_invalid_tuning(self):
        for bad in ((1,8),(-1,12),(15,10,9),False,16400):
            with self.assertRaises(ValueError):
                recall_only(bad,8)
        for weights in ((.7,.7),(.5,float("nan")),(1,False),(-1.,2.),(0.,)):
            with self.assertRaises(ValueError):
                recall_only(10,8,weights=weights)

    def test_all_profiles_keep_rerank(self):
        ranks=[{"doc":{},"score":s} for s in (.91,.78,.76,.74,.01)]
        for name in ("baseline", *RECALL_PROFILES):
            with self.subTest(name=name),use_query_profile(name):
                self.assertEqual(profile_info()["rerank_lock"],[1,.10,.10,10])
                self.assertEqual(len(dynamic_top_k(ranks)),1)
        with use_query_profile("recall"):
            change=current_query_tuning()
            self.assertEqual((change.candidate_limits,change.branch_top_k,change.rrf_top_k,
                              change.rerank_min,change.score_drop), ((10,10),10,20,4,.20))
            self.assertEqual(len(dynamic_top_k(ranks)),4)

    def test_async_isolation(self):
        async def lookup(name):
            with use_query_profile(name):
                await asyncio.sleep(0)
                return await asyncio.to_thread(profile_info)
        async def run():
            return await asyncio.gather(lookup("baseline"),lookup("p1-dense20"),lookup("p1-25x8-w65"))
        with use_query_profile("baseline"):
            result=asyncio.run(run())
            self.assertIsNone(current_query_tuning())
        self.assertEqual([r["ann_candidate_k"] for r in result], [[5,5],[20,5],[25,25]])
        self.assertEqual(result[-1]["weights"],[.65,.35])

    def test_held_out_not_available(self):
        for split in ("holdout","all"):
            with patch.object(sys,"argv",["eval","--profile","p1-25x8","--split",split]), \
                 patch.object(sys,"stderr",io.StringIO()), self.assertRaises(SystemExit):
                options()


class Retrieval(unittest.TestCase):
    def search_fixture(self, name, direction):
        settings=SimpleNamespace(milvus_chunk_collection="fixture",timeout=9)
        with use_query_profile(name), patch.object(search,"hybrid_search",
                return_value=[[hit(i) for i in range(1,31)]]) as fetch:
            docs=search.search_encoded(None,settings,["测试型号"],[1.,0.],{1:.4},"IP",direction=direction)
            args=fetch.call_args
            self.assertEqual([r.limit for r in args.args[2]],profile_info()["ann_candidate_k"])
            self.assertTrue(all("item_name" in r.expr for r in args.args[2]))
            self.assertEqual(args.kwargs["limit"],profile_info()["branch_top_k"])
            self.assertEqual(list(args.kwargs["ranker_weights"]),profile_info()["weights"])
            self.assertIs(args.kwargs["version_settings"],settings)
            self.assertTrue(args.kwargs["norm_score"])
            self.assertEqual(len(docs),profile_info()["branch_top_k"])
            self.assertTrue(all(d["retrieval_directions"] == [direction] for d in docs))
            return docs

    def test_same_budget_in_question_and_hyde(self):
        for name in ("baseline","p1-dense20","p1-sparse20","p1-25x8","p1-25x8-w65"):
            for direction in ("question_vector","hyde_vector"):
                with self.subTest(name=name,direction=direction):
                    self.search_fixture(name,direction)

    def test_independent_rrf_cap(self):
        for name,expected in (("p1-20x15-cut10",10),("p1-20x15",15)):
            docs=self.search_fixture(name,"question_vector")
            with use_query_profile(name):
                plan={"enabled_directions":["question_vector"],"rrf_top_k":current_query_tuning().rrf_top_k}
                pool=node_rrf({"retrieval_plan":plan,"embedding_chunks":docs})["rrf_chunks"]
                self.assertEqual(len(pool),expected)

    def test_full_pool_differs_from_top_five(self):
        docs=self.search_fixture("p1-25x8","question_vector")
        scores=score_stage({("测试型号","7"),("测试型号","8")},docs,5)
        rows=[{**scores,"gold_count":2,"ms":1,"id":"X03"},
              {"gold_count":0,"retained":8,"ms":2,"id":"U01"}]
        result=summarize(rows)
        self.assertEqual(scores["gold_ranks"],[7,8])
        self.assertEqual(result["incomplete_top5"],["X03"])
        self.assertEqual(result["incomplete_pool"],[])
        self.assertEqual(result["all_evidence_retained"],1)
        self.assertEqual(result["recall_at_5"],0)


if __name__=="__main__":
    unittest.main()
