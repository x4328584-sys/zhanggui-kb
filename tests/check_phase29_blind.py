"""P29 第二批离线封存检查。只用合成占位符验证评分逻辑。"""
from copy import deepcopy
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.eval.manual_audit import phase28_blind, phase29_blind as blind


class OfflineCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(socket.socket, "connect", side_effect=AssertionError("禁止联网")):
            cls.before, cls.cases, cls.catalog = blind.load_suite()

    def test_seal_and_compatibility(self):
        self.assertIs(blind.assess, phase28_blind.assess)
        self.assertEqual((len(self.before), len(self.cases), len(self.catalog)), (81, 20, 9))
        self.assertEqual(sum(len(c["gold"]) for c in self.cases), 24)
        with patch.object(blind, "SEAL", "0" * 64), self.assertRaises(ValueError):
            blind.load_suite()
        with patch.object(blind, "active", return_value=self.before[:-1]), self.assertRaises(ValueError):
            blind.load_suite()

    def test_duplicate_file_or_gold_rejected(self):
        g = self.cases[0]["gold"][0]
        row = self.catalog[g["version"]][g["pk"]]
        with self.assertRaises(ValueError):
            blind._isolated(self.cases, self.catalog, {row["source_file_sha256"]}, set())
        with self.assertRaises(ValueError):
            blind._isolated(self.cases, self.catalog, set(), {blind.normalize(row["content"])})

    def test_anchor_drift(self):
        changed = deepcopy(self.cases)
        changed[0]["gold"][0]["terms"].append("synthetic-tampered-evidence")
        with self.assertRaises(ValueError):
            blind._validate(changed, self.catalog, {n:v for v,n,_ in self.before})

    def test_strict_source_rules(self):
        for c in self.cases:
            if not c["gold"]:
                continue
            docs = []
            for g in c["gold"]:
                d = self.catalog[g["version"]][g["pk"]]
                docs.append(dict(d, text=d["content"].strip()))
            markers = "".join(f"[{i}]" for i in range(1, len(docs)+1))
            result = dict(answer_status="generated", item_names=c["items"], context_chunks=docs,
                          answer=markers)
            out = blind.assess(c, result, self.catalog)
            self.assertTrue(out["complete"] and out["all_sources_cited"])
            self.assertFalse(out["strict"])
            self.assertTrue(all(type(v) in (bool, int) for v in out.values()))
            item = dict(c, checks=["示意"])
            answer = "示意" + markers
            self.assertTrue(blind.assess(item, dict(result, answer=answer), self.catalog)["strict"])
            for delta in (dict(answer=answer.replace("[1]", "[M1]")),
                          dict(answer=answer+"[99]"), dict(item_names=["其他型号"]),
                          dict(context_chunks=[dict(docs[0], text="伪造正文"), *docs[1:]])):
                self.assertFalse(blind.assess(item, {**result, "answer":answer, **delta},
                                              self.catalog)["strict"])

    def test_abstention(self):
        cases = [c for c in self.cases if not c["gold"]]
        for c, value in zip(cases, ("42 dB", "999 万", "456 W", "999 kg"), strict=True):
            result = dict(answer_status="generated", item_names=c["items"], context_chunks=[],
                          answer=c["items"][0] + " 的手册没有给出该信息。")
            self.assertTrue(blind.assess(c, result, self.catalog)["gap_without_value"])
            for delta in (dict(answer_status="needs_clarification"), dict(answer="请补充型号"),
                          dict(answer=result["answer"] + "猜测为" + value), dict(item_names=[])):
                self.assertFalse(blind.assess(c, dict(result, **delta), self.catalog)["gap_without_value"])


if __name__ == "__main__":
    unittest.main()
