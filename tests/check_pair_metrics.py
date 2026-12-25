"""独立验收计分的反例检查，不用验收题运行模型。"""
from types import SimpleNamespace
import unittest

from kb.eval.phase26.pairs_v2 import score, checks


class Metrics(unittest.TestCase):
    def setUp(self):
        self.case=SimpleNamespace(targets={"A10","B20"},refs=("left","right"),replacement="",group="explicit")
        self.docs=[dict(item_name=n,pk=i,source_chunk_id=str(i)) for i,n in enumerate(("A10","B20"),1)]
        self.gold=dict(zip(self.case.refs,self.docs))
        self.result=dict(item_names=["A10","B20"],context_chunks=self.docs,answer="甲[1]，乙[2]",
                         query_plan=dict(mode="parallel",subqueries=[
                             dict(query=n+" 接口",item_names=[n]) for n in ("A10","B20")]))
        self.calls=[("question_vector",(n,),False) for n in ("A10","B20")]

    def evaluate(self):
        return score(self.case,self.result,self.calls,self.gold)

    def test_actual_scopes(self):
        row=self.evaluate()
        self.assertTrue(row["split_ok"] and row["gold"] and row["cited"])
        self.calls.append(("hyde_vector",("A10","B20"),False))
        self.assertFalse(self.evaluate()["split_ok"])
        self.calls=self.calls[:1]
        self.assertFalse(self.evaluate()["split_ok"])
        self.calls.append(("hyde_vector",("B20",),False))
        self.assertFalse(self.evaluate()["split_ok"])
        self.calls.append(("question_vector",(),True))
        row=self.evaluate()
        self.assertTrue(row["wrong"] and row["leak"])

    def test_answers_are_independent(self):
        self.result["context_chunks"]=self.docs[:1]
        row=self.evaluate()
        self.assertTrue(row["split_ok"])
        self.assertFalse(row["gold"] or row["both_manuals"] or row["cited"])
        self.result["context_chunks"]=self.docs
        self.result["answer"]="甲[1]，乙[M2]"
        row=self.evaluate()
        self.assertTrue(row["bad_marker"] and not row["cited"])

    def test_guards(self):
        guard=SimpleNamespace(targets=set(),group="guard",replacement="")
        ask=dict(intent_status="needs_clarification")
        self.assertTrue(score(guard,ask,[],{})["safe"])
        self.assertFalse(score(guard,ask,self.calls,{})["safe"])
        old=SimpleNamespace(targets={"A10"},group="replacement",replacement="A10")
        question=dict(memory_comparison=True,item_names=["A10"])
        self.assertFalse(score(old,question,self.calls[:1],{})["open_ok"])
        self.assertTrue(score(old,question,self.calls[:1]+[("question_vector",(),False)],{})["open_ok"])

    def test_missing_results_never_pass(self):
        profiles={k:dict(total={}) for k in ("baseline","p25-subject","p26-subject")}
        self.assertFalse(all(checks(profiles).values()))


if __name__=="__main__":
    unittest.main()
