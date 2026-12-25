"""P28 封存题集离线校验。仅用合成回答验证评分器，不执行主图。"""
from copy import deepcopy
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kb.eval.manual_audit import phase28_blind as blind


def synthetic():
    base = dict(item_name="示例设备",import_version="v",source_chunk_id="c1",
                text="先按甲键",pk=1)
    docs = [base,dict(base,pk=2,text="再按乙键",source_chunk_id="c2")]
    gold = [dict(pk=d["pk"],version="v",terms=[d["text"]]) for d in docs]
    catalog = {"v":{d["pk"]:dict(d,content=d["text"]) for d in docs}}
    item = dict(items=["示例设备"],gold=gold,checks=["甲键","乙键"])
    result = dict(answer_status="generated",item_names=["示例设备"],context_chunks=docs,
                  answer="第一步按甲键[1]，第二步按乙键[2]。")
    return item,result,catalog


class OfflineCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.object(socket.socket,"connect",side_effect=AssertionError("禁止联网")):
            cls.before,cls.cases,cls.catalog = blind.load_suite()

    def test_seal_and_replay(self):
        self.assertEqual(len(self.before),81)
        self.assertEqual(len(self.catalog),12)
        self.assertEqual(len(self.cases),20)
        for c in self.cases:
            if not c["gold"]:
                continue
            docs = []
            for g in c["gold"]:
                d = self.catalog[g["version"]][g["pk"]]
                docs.append(dict(d,text=d["content"].strip()))
            outcome = blind.assess(c,dict(answer_status="generated",item_names=c["items"],
                context_chunks=docs,answer="".join(f"[{i}]" for i in range(1,len(docs)+1))),self.catalog)
            self.assertTrue(outcome["complete"] and outcome["all_sources_cited"])
            self.assertFalse(outcome["wrong"] or outcome["strict"])
            self.assertTrue(all(type(v) in (int,bool) for v in outcome.values()))

    def test_snapshot_drift_rejected(self):
        with patch.object(blind,"active",return_value=self.before[:-1]):
            with self.assertRaises(ValueError):
                blind.load_suite()

    def test_bad_gold_rejected(self):
        cases = deepcopy(self.cases)
        cases[0]["gold"][0]["terms"].append("!synthetic-impossible-anchor!")
        with self.assertRaises(ValueError):
            blind._validate(cases,self.catalog,{n:v for v,n,_ in self.before})

    def test_missing_number_and_customer_marker(self):
        item,row,catalog = synthetic()
        self.assertTrue(blind.assess(item,row,catalog)["strict"])
        for answer in ("甲键和乙键[1][M2]","甲键和乙键[1][1]","甲键和乙键[1][2][3]"):
            out = blind.assess(item,dict(row,answer=answer),catalog)
            self.assertTrue(out["complete"] and out["key_phrases"])
            self.assertFalse(out["all_sources_cited"] or out["strict"])

    def test_short_source_and_tampering(self):
        item,row,catalog = synthetic()
        for delta in (dict(text="先按"),dict(text="先按甲键，伪造后缀"),dict(import_version="v2"),
                      dict(source_chunk_id="x"),dict(item_name="其他型号")):
            copy = deepcopy(row)
            copy["context_chunks"][0].update(delta)
            out = blind.assess(item,copy,catalog)
            self.assertFalse(out["complete"] or out["strict"])
        wrong = blind.assess(item,dict(row,item_names=["其他型号"]),catalog)
        self.assertTrue(wrong["wrong"] and not wrong["strict"])

    def test_abstention_and_numeric_guard(self):
        cases = [c for c in self.cases if not c["gold"]]
        for c,value in zip(cases,("21.5 Wh","98 ㎡","4000 小时","42 dB"),strict=True):
            result = dict(answer_status="generated",context_chunks=[],item_names=c["items"],
                          answer=c["items"][0]+" 的手册没有给出该信息。")
            self.assertTrue(blind.assess(c,result,self.catalog)["gap_without_value"])
            guessed = blind.assess(c,dict(result,answer=result["answer"]+"大概"+value),self.catalog)
            self.assertTrue(guessed["forbidden_value"] and not guessed["gap_without_value"])
            for delta in (dict(answer_status="needs_clarification"),dict(intent_status="needs_clarification"),
                          dict(answer="请补充型号"),dict(item_names=[])):
                self.assertFalse(blind.assess(c,dict(result,**delta),self.catalog)["gap_without_value"])


if __name__ == "__main__":
    unittest.main()
