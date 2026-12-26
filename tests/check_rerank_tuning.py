"""第二阶段离线验收。只读开发题和临时合成样例，不连接服务。"""
from copy import deepcopy
from dataclasses import replace
import io
import json
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.query_process.agent.nodes import node_rerank as node
from app.query_process.evidence_constraints import requested_dimension, supports_quantity
from app.query_process.tuning import (RECALL_PROFILES, RERANK_PROFILES, rerank_only, use_query_profile)
from kb.eval.rerank_sweep import evaluate, strategies, summarize, validate_scores
from kb.eval.retrieval_data import load_cases
from kb.eval.retrieval_eval import fingerprint, options, validate_acceptance


def hit(name, score, text="产品说明", source="local"):
    return {"score": score, "doc": {"item_name": name, "text": text, "source": source}}


def choose(rows, question, names=()):
    return node.select_evidence(rows, query=question, item_names=names, policy=RERANK_PROFILES["p2-guard5"])


class RerankRules(unittest.TestCase):
    def test_grid_locks_retrieval(self):
        p1 = RECALL_PROFILES["p1-25x8"]
        grid = dict(strategies())
        self.assertEqual(len(grid), 68)
        for policy in grid.values():
            self.assertEqual(replace(policy, min_relevance=.1, score_drop=.1, rerank_min=1,
                                     local_cap=10, match_model=False, check_units=False), p1)

    def test_scoring_constraints(self):
        for kwargs in [{"floor":True}, {"floor":-1}, {"floor":float("nan")}, {"cap":11},
                       {"cap":2,"minimum":3}, {"gap":0}, {"minimum":False}, {"units":"yes"}]:
            with self.assertRaises(ValueError):
                rerank_only(**kwargs)
        rows = [hit("甲", .7), hit("甲", .45), hit("甲", .39)]
        self.assertEqual(len(node.select_evidence(rows, policy=rerank_only(minimum=3, floor=.4))), 2)
        self.assertFalse(node.select_evidence(rows, policy=rerank_only(floor=.75)))
        self.assertEqual(len(node.select_evidence(rows, policy=rerank_only(gap=.3))), 3)

    def test_single_model_before_cliff(self):
        rows = [hit("Brand Q4200B", .55), hit("Brand Q4200", .40), hit("Brand Q4200", .39)]
        backup = deepcopy(rows)
        result = choose(rows, "q4200 打印时很吵，能调吗")
        self.assertEqual(result, rows[1:])
        self.assertEqual(rows, backup)
        with use_query_profile("p1-25x8"):
            self.assertEqual(node.select_evidence(rows, query="Q4200"), rows[:1])
        self.assertEqual(choose(rows, "Q4200", ["Brand Q4200B", "Brand Q4200"]), rows[:1])

    def test_no_ambiguous_narrowing(self):
        rows = [hit("Brand Q4200", .85), hit("Brand Q4200B", .84)]
        for query in ("Q4200 和 Q4200B 对比", "Q4200、另一款", "Q4200 与旧款区别",
                      "Q4200 Q7777", "哪款好", "Q420", "Q4200 兼容哪些设备"):
            self.assertEqual(choose(rows, query), rows)
        both = rows + [hit("Other Q4200", .83)]
        self.assertEqual(choose(both, "Q4200 参数"), both)

    def test_positive_numeric_conversions(self):
        for q, text in (("亮度多少尼特？", "显示亮度为 320 cd/m²"), ("保修多少个月", "整机保修三年"),
                        ("需要几秒钟", "约 2 分钟"), ("多重，多少公斤", "重 980 g"),
                        ("接口几伏", "电压为 5000 mV"), ("频率多少赫兹", "最高 1.2 kHz"),
                        ("尺寸几厘米", "223 mm"), ("功率多少瓦", "功率 (W) | 35"),
                        ("占多少GB", "512 MB"), ("声音多少分贝", "约 40 dB(A)")):
            with self.subTest(q=q):
                self.assertIsNotNone(requested_dimension(q))
                rows = [hit("甲", .95), hit("甲", .72, text)]
                self.assertEqual(choose(rows, q), rows[1:])

    def test_no_spurious_units(self):
        for q, text in (("亮度多少尼特", "机型 Unit301，亮度调节"), ("多少个月", "开机等待30秒"),
                        ("输出多少安", "支持 A4 打印"), ("多少千克", "支持3G网络"),
                        ("屏幕多少英寸", "产品型号 X6700m"), ("多少瓦", "电压为 220 V")):
            self.assertFalse(supports_quantity(text, requested_dimension(q)))
            self.assertEqual(choose([hit("甲", .98, text)], q), [])

    def test_no_multi_intent_gate_or_web_suppression(self):
        for q in ("屏幕亮度怎么调", "分别多少瓦", "有几种模式", "多少瓦，如何设置",
                  "多少瓦时", "有多少种键盘", "多少公斤？有保修吗"):
            self.assertIsNone(requested_dimension(q))
        web = hit("网", .8, "其他资料", source="web")
        self.assertEqual(choose([hit("甲", .9), web], "容量多少GB"), [web])

    def test_cap_and_web_budget(self):
        rows = [hit("甲", .9)]*8 + [hit("网", .8, source="web")]*4
        self.assertEqual(len(choose(rows, "如何使用")), 7)
        with use_query_profile("baseline"):
            self.assertEqual(len(node.select_evidence(rows)), 10)

    def test_full_node_no_fallback(self):
        docs = [{"doc_id":1, "chunk_id":1, "text":"通用资料", "source":"local", "title":"说明"}]
        with use_query_profile("p2-guard5"), patch.object(node,"merge_documents",return_value=docs), \
                patch.object(node,"score_documents",return_value=[{"doc":docs[0],"score":.99}]):
            out = node.node_rerank({"rewritten_query":"产品重多少公斤"})
        self.assertEqual(out["reranked_docs"], [])
        self.assertEqual(out["reranked_chunks"], [])

    def test_holdout_and_invalid_replay_rejected(self):
        for name in RERANK_PROFILES:
            with patch.object(sys,"argv",["eval","--profile",name,"--split","holdout"]), \
                    patch.object(sys,"stderr",io.StringIO()), self.assertRaises(SystemExit):
                options()
        with self.assertRaises(ValueError):
            evaluate([{"split":"holdout"}], [{}], [{}], {}, rerank_only())

    def test_holdout_requires_unchanged_config(self):
        cfg = dict(split="holdout", profile="p2-guard5", at=5, device="cpu", local_cap=5)
        with TemporaryDirectory() as folder, patch("kb.eval.retrieval_eval.DATA", Path(folder)):
            (Path(folder) / "retrieval_baseline.json").write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "相同配置"):
                validate_acceptance({"config": dict(cfg, split="dev", local_cap=8)}, cfg, {})
        with patch.object(sys,"argv",["eval","--profile","p2-guard5","--split","all",
                                      "--accept-frozen","invalid"]), patch.object(sys,"stderr",io.StringIO()), \
                self.assertRaises(SystemExit):
            options()

    def test_acceptance_version_guard(self):
        cfg = dict(split="holdout", profile="p2-guard5", at=5, device="cpu", local_cap=5)
        versions = {"甲":"v1"}
        frozen = {"config":dict(cfg, split="dev"), "dataset_sha256":"same", "overall":{"cases":40},
                  "versions_sha256":fingerprint(versions), "vs_baseline":{"compatible":True}}
        ref = {"dev_sha256":"same", "versions_sha256":fingerprint(versions), "split":{"dev":{"cases":40}}}
        with patch.object(Path,"read_text",return_value=json.dumps(ref)):
            self.assertEqual(validate_acceptance(frozen, cfg, versions), fingerprint(frozen))
            with self.assertRaises(ValueError):
                validate_acceptance(frozen, cfg, {"甲":"v2"})
            with self.assertRaises(ValueError):
                validate_acceptance(dict(frozen, overall={"cases":1}), cfg, versions)

    def test_score_cache_integrity(self):
        key = dict(item_name="甲", source_chunk_id="A")
        rows = [{"id":"T01", "rrf":{"ranking":[key]}}]
        report = {"dataset_sha256":"a", "versions_sha256":"b", "config":{"at":5}}
        scored = {"id":"T01","scores":[dict(key, score=.8)]}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            def write_cache(record):
                content = json.dumps(record)
                (root/"scores.jsonl").write_text(content,encoding="utf-8")
                meta = dict(report, input_sha256=fingerprint(rows), scores_sha256=fingerprint(content), count=1)
                (root/"manifest.json").write_text(json.dumps(meta), encoding="utf-8")
            write_cache(scored)
            self.assertEqual(validate_scores(root, report, rows), [scored])
            with self.assertRaises(ValueError):
                validate_scores(root, dict(report, versions_sha256="c"), rows)
            (root/"scores.jsonl").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                validate_scores(root, report, rows)
            write_cache(dict(scored, scores=[dict(key, score=.8, source_chunk_id="wrong")]))
            with self.assertRaises(ValueError):
                validate_scores(root, report, rows)

    def test_negative_separate(self):
        stats = summarize([dict(id="a", gold_count=1, retained=1, recall=1, rr=1, all_hit=1,
                                complete_retained=1), dict(id="b", gold_count=0, retained=0)])
        self.assertEqual((stats["recall_at_5"],stats["mean_retained"],stats["negative_nonempty_rate"]),
                         (1,.5,0))


class ManualQuotes(unittest.TestCase):
    def test_real_manual_positive_quotes(self):
        cases = {c["id"]: c for c in load_cases("dev")}
        for code, q in (("P01","配网时按几秒？"), ("M07","菜单停留多少秒？")):
            fragments = [hit("已选型号", .8, e["quote"]) for e in cases[code]["evidence"]]
            self.assertTrue(choose(fragments, q))


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
