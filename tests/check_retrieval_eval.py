"""第零阶段回归。只用固定题库、本地原始引文和伪造候选，不连接 Milvus 或模型。"""
from copy import deepcopy
from pathlib import Path
import sys
import json
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.eval.retrieval_data import DATA, load_cases, validate_cases, match_evidence, source_key
from kb.eval.retrieval_metrics import score_stage, measured, summary, grouped, latency
from kb.eval.retrieval_eval import fingerprint, options, trial
from kb.eval.retrieval_report import dev_delta, markdown


def ref(item="甲", code="A"):
    return {"item_name": item, "source_chunk_id": code, "quote": "原文"}


def case(code="A01"):
    return {"id": code, "group": "跨型号", "split": "dev", "item_names": ["甲", "乙"],
            "question": "两款各有多重？", "evidence": [ref(), ref("乙")]}


TIMES = dict(search=11, rrf=1, rerank=4, total=16)


class FrozenCatalog(unittest.TestCase):
    def test_frozen_catalog(self):
        rows = load_cases("all")
        self.assertEqual(len(rows), 50)
        self.assertEqual(len(load_cases()), 40)
        self.assertEqual(len(load_cases("holdout")), 10)
        self.assertEqual(sum(not r["evidence"] for r in rows), 4)
        self.assertEqual(sum(r["group"] == "跨型号" for r in rows), 4)
        self.assertEqual(sum(not r["item_names"] for r in rows), 3)
        self.assertEqual(sum(len(c["evidence"]) for c in rows[:24]), 43)
        self.assertEqual(sum(len(c["evidence"]) for c in rows), 70)
        self.assertEqual(len({source_key(e) for c in rows for e in c["evidence"]}), 41)
        self.assertEqual(sum(len({source_key(e) for e in c["evidence"]}) == 2 for c in rows[:24]), 3)


class Dataset(unittest.TestCase):
    def test_split_and_identity(self):
        first = case()
        other = dict(case("A02"), question="另一道题", split="holdout")
        with self.assertRaisesRegex(ValueError, "重叠"):
            validate_cases([first,other])
        with self.assertRaisesRegex(ValueError, "重复"):
            validate_cases([first, deepcopy(first)])
        with self.assertRaisesRegex(ValueError, "对比证据"):
            validate_cases([dict(first, evidence=[ref()])])
        with self.assertRaisesRegex(ValueError, "缺失事实"):
            validate_cases([dict(first, evidence=[])])

    def test_remap_rejects_ambiguous_or_changed_text(self):
        refs = [dict(e, content="对应原文", pk=i+2000) for i,e in enumerate(case()["evidence"])]
        self.assertEqual(match_evidence([case()], refs), 2)
        with self.assertRaisesRegex(ValueError, "冲突"):
            match_evidence([case()], refs + [dict(refs[0], pk=9)])
        with self.assertRaisesRegex(ValueError, "错位"):
            match_evidence([case()], refs[:1])
        with self.assertRaisesRegex(ValueError, "错位"):
            match_evidence([case()], [dict(refs[0], content="已变更"),refs[1]])


class Metrics(unittest.TestCase):
    def test_multi_evidence_and_fixed_denominator(self):
        gold = {("甲","A"),("乙","A")}
        docs = [ref("甲","X"),ref(),ref("乙")]
        scores = score_stage(gold, docs, 2)
        self.assertEqual(scores["gold_ranks"], [2,3])
        self.assertEqual((scores["recall"],scores["rr"],scores["precision"]), (0.5,0.5,0.5))
        self.assertEqual((scores["all_hit"],scores["complete_retained"]), (0,1))
        self.assertEqual(score_stage(gold, docs[1:], 5)["precision"], 2/5)
        self.assertEqual(score_stage(gold, [], 5)["rr"], 0)
        with self.assertRaises(ValueError):
            score_stage(gold, [ref(),ref()], 5)
        with self.assertRaises(ValueError):
            score_stage(gold, [], 0)

    def test_macro_and_negative_isolation(self):
        pos = case()
        pos["evidence"].append(ref())
        stage = {"rrf":[ref(),ref("乙")], "rerank":[ref()]}
        a = measured(pos, stage, TIMES, 5)
        b = measured(dict(pos,id="A02",evidence=[ref()]), stage, TIMES, 5)
        neg = dict(pos,id="U01",evidence=[],absent_fact="测试",group="无答案")
        c = measured(neg, dict(stage,rerank=[]), TIMES, 5)
        data = summary([a,b,c])
        self.assertEqual(a["gold_count"], 2)
        self.assertEqual(data["rerank"]["recall_at_k"], .75)
        self.assertEqual(data["rerank"]["mrr_at_k"], 1)
        self.assertEqual(data["rerank"]["all_evidence_at_k"], .5)
        self.assertEqual(data["rerank"]["negative_nonempty_rate"], 0)
        self.assertEqual(data["rrf"]["negative_nonempty_rate"], 1)
        self.assertEqual(data["rerank"]["incomplete_ids"], ["A01"])
        self.assertIsNone(grouped([c])["group"]["无答案"]["rerank"]["mrr_at_k"])
        self.assertIsNone(summary([a])["rrf"]["negative_nonempty_rate"])

    def test_scope_and_subset(self):
        with self.assertRaisesRegex(ValueError, "越过"):
            measured(case(), {"rrf":[ref("丙")], "rerank":[]}, TIMES, 5)
        with self.assertRaisesRegex(ValueError, "候选之外"):
            measured(case(), {"rrf":[ref()], "rerank":[ref("乙")]}, TIMES, 5)
        self.assertEqual(latency(list(range(20,0,-1))), {"p50":10, "p95":19})

    def test_actual_rrf_and_rerank_no_generation(self):
        from app.query_process.agent.nodes import node_search_embedding, node_rerank
        docs = [dict(e, pk=i, content="候选打印内容", file_title="测试",score=1/i,
                     collection_name="fixture",source_type="milvus")
                for i,e in enumerate(case()["evidence"],1)]
        plan = {"enabled_directions":["question_vector"], "rrf_top_k":10}
        with patch.object(node_search_embedding, "perform_embedding_search",return_value={"chunks":docs}) as call, \
             patch.object(node_rerank,"score_pairs",return_value=[.01,.98]), \
             patch.object(node_rerank,"load_reranker_config",return_value=object()):
            report = trial(case(), None, plan, 5)
        call.assert_called_once_with(case()["question"],["甲","乙"],None)
        self.assertEqual(report["rrf"]["gold_ranks"], [1,2])
        self.assertEqual(report["rerank"]["ranking"][0]["item_name"], "乙")
        self.assertEqual(report["rerank"]["gold_ranks"], [1])
        encoded = json.dumps(report,ensure_ascii=False)
        for fragment in ("候选打印内容","原文","两款各有多重","测试"):
            self.assertNotIn(fragment,encoded)


class Baseline(unittest.TestCase):
    def setUp(self):
        self.base = json.loads((DATA/"retrieval_baseline.json").read_text(encoding="utf-8"))
        self.dev = dict(self.base, dataset_sha256=fingerprint(load_cases()),
                        config=dict(self.base["config"],split="dev"),
                        overall=deepcopy(self.base["split"]["dev"]))

    def test_reference_and_delta(self):
        self.assertEqual(self.base["dataset_sha256"], fingerprint(load_cases("all")))
        self.assertIsNone(dev_delta(self.base,self.base))
        delta = dev_delta(self.dev,self.base)
        self.assertTrue(delta["compatible"])
        self.assertEqual(delta["rerank"]["mrr_at_k"], 0)
        self.assertFalse(delta["rrf"]["lost"])
        ids = self.dev["overall"]["rrf"]["incomplete_ids"]
        solved = ids.pop()
        ids.append("A99")
        delta = dev_delta(self.dev,self.base)
        self.assertEqual(delta["rrf"]["lost"],["A99"])
        self.assertEqual(delta["rrf"]["gained"],[solved])
        for key in ("dataset_sha256","versions_sha256"):
            self.assertFalse(dev_delta(dict(self.dev,**{key:"different"}),self.base)["compatible"])
        self.dev["config"]["at"]=10
        self.assertFalse(dev_delta(self.dev,self.base)["compatible"])

    def test_recall_only_pool_and_rerank_lock(self):
        cfg = self.dev["config"]
        cfg.update(profile="p1-25x8", branch_top_k=8, ann_candidate_k=[25, 25])
        rrf = self.dev["overall"]["rrf"]
        rrf.update(incomplete_pool_ids=[], all_evidence_retained=1.0)
        delta = dev_delta(self.dev, self.base)["rrf"]
        self.assertEqual(delta["gained"], [])
        self.assertEqual(delta["pool_gained"], sorted(rrf["incomplete_ids"]))
        self.assertGreater(delta["all_evidence_retained"], 0)
        for key in ("rerank_min", "score_drop", "min_relevance", "rerank_max"):
            with self.subTest(key=key), patch.dict(cfg, {key: cfg[key] + 1}):
                self.assertFalse(dev_delta(self.dev, self.base)["compatible"])

    def test_cli_separates_holdout_and_probes(self):
        import io
        for args in (["--split","all","--profile","recall"],["--split","holdout","--case","P03"],
                     ["--sanitize"],["--at","0"]):
            with patch.object(sys,"argv",["eval"]+args),patch.object(sys,"stderr",io.StringIO()):
                with self.assertRaises(SystemExit):
                    options()

    def test_markdown(self):
        report = dict(self.dev,group={},scope={},elapsed_seconds=20.0,peak_cuda_allocated_mib=None,
                      split={"dev":self.dev["overall"]},vs_baseline=dev_delta(self.dev,self.base))
        result = markdown(report)
        for text in ("MRR@5", "P95","调参集基线","相对第零阶段","cases.jsonl"):
            self.assertIn(text,result)
        self.assertNotIn("留出集",result)


if __name__ == "__main__":
    unittest.main()
