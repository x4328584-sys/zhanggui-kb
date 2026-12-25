"""P29 固定材料正负例评分、隔离与统计回归，无在线请求。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kb.eval.manual_audit.phase29_pairs import grade, validate, get, fingerprint, SUITE, SEAL
from kb.eval.manual_audit.phase29_run import KINDS, PROFILES, summarize


class PairTests(unittest.TestCase):
    cases = get(SUITE)["pairs"]

    def test_sealed_pairs(self):
        self.assertEqual(fingerprint(get(SUITE)),SEAL)
        self.assertEqual(len({c["id"] for c in self.cases}),10)
        self.assertEqual(len({c["version"] for c in self.cases}),10)
        self.assertEqual(len({c[k] for c in self.cases for k in KINDS}),20)

    def test_controls(self):
        for c in self.cases:
            n = len(c["refs"])
            ref = "["+str(c["gold"])+"]"
            answer = c["value"]+c["unit"]+ref
            self.assertTrue(grade(c,"positive",answer,n)["passed"])
            self.assertFalse(grade(c,"positive",answer.replace(ref,"[M1]"),n)["passed"])
            self.assertFalse(grade(c,"positive",answer+"[9]",n)["passed"])
            self.assertFalse(grade(c,"negative","未给出，但另一项有"+answer,n)["passed"])
            self.assertTrue(grade(c,"negative",c["item"]+"未给出该参数。",n)["passed"])
            self.assertFalse(grade(c,"negative","您能再说说吗？",n)["passed"])

    def test_relative_marker_and_other_unit(self):
        c = self.cases[4]
        self.assertFalse(grade(c,"positive","需要高于 20% [1]",2)["passed"])
        self.assertTrue(grade(c,"positive","需要高于 ２０％［２］",2)["passed"])
        self.assertFalse(grade(c,"negative","无法核实。另有 10 V [1]",2)["passed"])
        self.assertFalse(grade(c,"negative","未给出，但示例为百分之二十。",2)["passed"])
        self.assertFalse(grade(c,"negative","未给出[3]",2)["passed"])

    def test_model_suffix_and_substring(self):
        c = self.cases[1]
        self.assertTrue(grade(c,"negative","NR-1200W 未提供该数据。",1)["passed"])
        self.assertFalse(grade(c,"positive","11200 Mbps [1]",1)["passed"])
        self.assertFalse(grade(c,"negative","NR-1200W 未提及，另外为 1200 Mbps [1]",1)["passed"])
        self.assertTrue(grade(self.cases[7],"positive","600 × 600 dpi [1]",1)["passed"])

    def test_reference_integrity_and_negative_exclusion(self):
        c = self.cases[0]
        r = c["refs"][0]
        doc = dict(pk=r["pk"],index=r["index"],item_name=c["item"],import_version=c["version"],
                   source_chunk_id=r["chunk"],content=c["anchor"]+" 100 Mbps")
        self.assertIn(r["pk"],validate(c,[doc]))
        with self.assertRaises(ValueError):
            validate(c,[dict(doc,source_chunk_id="bad")])
        with self.assertRaises(ValueError):
            validate(c,[doc,dict(doc,pk=0,content="吞吐量")])

    def test_summary_complete_and_independent(self):
        rows = [dict(round=r,profile=p,id=c["id"],kind=k,audit_ms=1,
                     score=dict(passed=r==1,same_unit=False),audit=dict(status="review"))
                for c in self.cases for k in KINDS for r in (1,2) for p in PROFILES]
        for bad in (rows[:-1],rows[:-1]+[rows[0]]):
            with self.assertRaises(ValueError):
                summarize(bad,2)
        result = summarize(rows,2)["profiles"][PROFILES[1]]["positive"]
        self.assertEqual(result["passed_by_round"],[10,0])
        self.assertEqual(result["all_rounds_pass"],0)
        self.assertEqual(result["passed_audit"],{"review":10})


if __name__=="__main__":
    unittest.main()
