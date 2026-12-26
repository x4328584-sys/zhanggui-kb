"""判分与隔离的纯合成测试，不运行真实题。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kb.eval.manual_audit.phase30_holdout import (
    ARMS, COUNTS, FROZEN, OUT, QUESTIONS, ROOT, digest, read, validate, stamp,
)
from kb.eval.manual_audit.phase30_judge import grade,decision,summarize

A,B="甲牌 Y100","乙牌 N200"
PAIR=dict(kind="pair",items=[A,B])


def answer():
    return dict(item_names=[A,B],context_chunks=[dict(item_name=n) for n in [A,B]],
                query_plan=dict(mode="parallel",subqueries=[dict(item_names=[n],query=n+" 参数") for n in [A,B]]),
                answer="甲[1]，乙[2]。")


def call(n):
    return ("question_vector",(n,),n+" 参数")


class TestScoring(unittest.TestCase):
    def test_scoped(self):
        r=answer()
        self.assertTrue(grade(PAIR,r,[call(A),call(B)],{})["ok"])
        self.assertFalse(grade(PAIR,r,[call(A)],{})["ok"])
        self.assertFalse(grade(PAIR,r,[call(A),call(B),("hyde_vector",(A,B),"")],{})["ok"])
        self.assertTrue(grade(PAIR,r,[call(A),call(B),("hyde_vector",(),"")],{})["wrong"])
        r["query_plan"]["subqueries"][1]["query"]=A
        self.assertFalse(grade(PAIR,r,[call(A),call(B)],{})["ok"])

    def test_wrong_context(self):
        r=answer()
        r["context_chunks"][1]["item_name"]="丙牌"
        self.assertTrue(grade(PAIR,r,[call(A),call(B)],{})["wrong"])

    def test_must_ask(self):
        guard=dict(kind="guard",items=[])
        r=dict(intent_status="needs_clarification")
        self.assertTrue(grade(guard,r,[],{})["ok"])
        self.assertFalse(grade(guard,r,[call(A)],{})["ok"])
        self.assertFalse(grade(guard,{},[],{})["ok"])

    def test_catalog(self):
        c=dict(kind="buy",items=[],category="屏幕")
        inv={"屏幕":{"ref":A}}
        r=dict(item_names=[A],answer="推荐[1]。",answer_citations=[dict(evidence_id="ref")])
        self.assertTrue(grade(c,r,[],inv)["ok"])
        r["answer"]="[2]"
        self.assertTrue(grade(c,r,[],inv)["bad_refs"])
        r["answer"]="[1]"
        r["item_names"]=[B]
        self.assertFalse(grade(c,r,[],inv)["ok"])

    def test_series(self):
        name="D850/D850x"
        c=dict(kind="series",items=[name],variants=["D850","D850x"])
        rows=[dict(item_names=[name],query=q) for q in ("D850 怎样开机","D850x 如何开机")]
        r=dict(item_names=[name],query_plan=dict(mode="parallel",subqueries=rows))
        calls=[("question_vector",(name,),s["query"]) for s in rows]
        self.assertTrue(grade(c,r,calls,{})["ok"])
        self.assertFalse(grade(c,r,calls[:1],{})["ok"])
        self.assertFalse(grade(c,r,[calls[0],calls[0]],{})["ok"])

    def test_gate(self):
        cases=[dict(group=g,kind=k) for g,items in COUNTS.items() for k,n in items.items() for _ in range(n)]
        standard=[dict(ok=True,routed=True,private="omitted") for c in cases]
        old=deepcopy(standard)
        old[0]["ok"]=False
        report=summarize(cases,dict(zip(ARMS,[old,standard])))
        self.assertNotIn("omitted",str(report))
        self.assertTrue(decision(report)["eligible_for_preview"])
        for field in ("error","bad_refs","memory","wrong"):
            failed=deepcopy(report)
            failed["control"][ARMS[1]][field]=1
            self.assertFalse(decision(failed)["eligible_for_preview"])
        report["primary"]["losses"]=1
        self.assertFalse(decision(report)["eligible_for_preview"])
        with self.assertRaises(ValueError):
            summarize(cases[:-1],dict(zip(ARMS,[old,standard])))

    def test_duplicate_and_stamp(self):
        with self.assertRaises(ValueError):
            validate([dict(query="重复",items=[])]*32,{},set(),set(),set())


class HistoricalSeal(unittest.TestCase):
    def test_historical_seal_and_drift(self):
        # 首次执行前必须是登记时的应用。验收结束并迭代后旧入口必须拒绝复用。
        frozen = OUT / "frozen_app.json"
        self.assertEqual(digest(frozen), FROZEN)
        if not (OUT / "result.json").exists():
            self.assertEqual(len(stamp()), 64)
            return
        seal = read(OUT / "seal.json")
        self.assertEqual(seal["question_file"], digest(QUESTIONS))
        self.assertEqual(seal["app"], FROZEN)
        self.assertEqual(digest(OUT / "result.json"),
                         "b19eb0b528f4929c65914f8a5251f283ae2864382741b0a770cfeee58dad802e")
        for path in ("started.json", "result.json"):
            self.assertEqual(read(OUT / path)["stamp"], seal["stamp"])
        if any(digest(ROOT / f) != original for f,original in read(frozen).items()):
            with self.assertRaisesRegex(ValueError, "^application drift$"):
                stamp()
        else:
            self.assertEqual(stamp(), seal["stamp"])


if __name__=="__main__":
    unittest.main()
