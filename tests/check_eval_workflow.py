"""离线验收评估入口、缺分诊断和同题复测；不连接数据库与裁判服务。"""
import csv
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.query_process.tuning import current_query_tuning, use_query_profile
from kb.eval import ragas_eval, report


class OfflineEvalChecks(unittest.TestCase):
    def test_source_gate_and_prompt_variants(self):
        from app.query_process.agent.nodes.node_answer_output import build_answer_prompt, select_answer_documents
        from app.query_process.agent.prompts.answer import ANSWER_SYSTEM_PROMPT
        state = {"original_query": "设备X如何设置亮度？", "item_names": ["设备X"], "reranked_docs": [
            {"pk": 1, "item_name": "设备X", "source_type": "milvus", "text": "手册正文", "score": .60},
            {"source_type": "web", "text": "网页正文", "score": .90}]}
        for profile, sources in [("baseline", ["milvus", "web"]), ("answer", ["milvus", "web"]),
                                 ("local-evidence", ["milvus"])]:
            with self.subTest(profile=profile), use_query_profile(profile):
                docs = select_answer_documents(state)
                self.assertEqual([d["source_type"] for d in docs], sources)
                system, user = build_answer_prompt(state, docs)
                self.assertTrue(system["content"].startswith(ANSWER_SYSTEM_PROMPT))
                self.assertEqual("2 到 5 句" in system["content"], profile != "baseline")
                self.assertEqual(json.loads(user["content"])["documents"][0]["citation_marker"], "[1]")

    def test_dynamic_topk_profiles_reset_and_keep_score_floor(self):
        from app.query_process.agent.nodes.node_rerank import dynamic_top_k
        rows = [{"doc": {"id": i}, "score": value}
                for i, value in enumerate((0.90, 0.72, 0.68, 0.66, 0.05))]
        with patch.dict(os.environ, RAG_QUERY_PROFILE="answer"):
            with use_query_profile("baseline"):
                self.assertEqual(len(dynamic_top_k(rows)), 1)
            with use_query_profile("recall"):
                self.assertFalse(current_query_tuning().focused_answer)
                self.assertEqual(len(dynamic_top_k(rows)), 4)
            self.assertTrue(current_query_tuning().focused_answer)

    def test_cache_and_paired_reports(self):
        import pandas as pd
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            qa = root / "qa.csv"
            qa.write_text('question,answer\n"测试设备：命令？","是，打开"\n另一个问题,参考\n', encoding="utf-8-sig")
            outputs = {"answer": ["回答", ""], "contexts": [["原始证据"], []],
                       "answer_status": ["generated", "error:RuntimeError"]}
            graph = AsyncMock(return_value=outputs)
            values = dict.fromkeys(report.METRICS, 0.95)
            values["answer_correctness"] = 0.35
            judge = SimpleNamespace(to_pandas=lambda: pd.DataFrame([values]))
            one, two = root / "original", root / "rejudged"
            for path in (one, two):
                path.mkdir()
            def run(directory, extra):
                args = ragas_eval.arguments(["--csv", str(qa), "--local-only", *extra])
                with patch("kb.eval.judge.step_1_init_eval_components", return_value=(None, None, [])), \
                     patch("kb.eval.judge.judge_config_signature", return_value={"model": "offline"}), \
                     patch("kb.eval.judge.step_5_run_ragas_evaluation", return_value=judge), \
                     patch("kb.eval.pipeline.step_3_run_pipeline", graph):
                    return ragas_eval.run_evaluation(args, directory)
            first = run(one, [])
            self.assertEqual(first["bad_cases"], 2)
            self.assertTrue(all(n == 1 for n in first["valid_counts"].values()))
            with (one / "bad_cases.csv").open(encoding="utf-8-sig", newline="") as stream:
                bad = list(csv.DictReader(stream))
            self.assertIn("漏项", bad[0]["review"])
            self.assertEqual(bad[1]["answer_correctness"], "")
            values["answer_correctness"] = 0.90
            rerun = ["--from-cache", str(one / "pipeline_cache.json"), "--compare-to", str(one)]
            run(two, rerun)
            delta = json.loads((two / "comparison.json").read_bytes())["metrics"]["answer_correctness"]
            self.assertEqual(delta["paired_count"], 1)
            self.assertAlmostEqual(delta["delta"], 0.55)
            graph.assert_awaited_once()
            # 改参考答案，即使题数相同，也不能混用缓存。
            qa.write_text(qa.read_text(encoding="utf-8-sig").replace("参考", "修改"), encoding="utf-8-sig")
            with self.assertRaises(ValueError):
                run(two, rerun[:2])
            with self.assertRaises(FileNotFoundError):
                run(two, ["--from-cache", str(root / "missing.json")])
            graph.assert_awaited_once()

    def test_bad_scores_and_csv_validation(self):
        self.assertIsNone(report.score_value(float("nan")))
        self.assertEqual(report.review_reasons("generated", dict.fromkeys(report.METRICS, .95), .5), [])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "qa.csv"
            for body in ("question,answer\nQ,\n", "question,answer\nQ,A\nQ,B\n"):
                path.write_text(body, encoding="utf-8")
                with self.assertRaises(ValueError):
                    report.step_2_load_test_samples_from_csv(path)


if __name__ == "__main__":
    unittest.main()
