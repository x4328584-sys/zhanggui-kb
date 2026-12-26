"""P29 三分支门槛、失败项计入和实验隔离。只用合成数据。"""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.query_process.tuning import PROFILES, use_query_profile
from kb.eval.manual_audit.phase29_gate import ARMS,RAW,PATH,decision
from kb.eval.manual_audit.phase29_combined import configure,summarize,structural
from kb.eval.manual_audit.phase29_outside import qualify,inspect_pool

FLAGS = dict(gap_only=True, table_kv=True, adjacent_steps=True)


class Thresholds(unittest.TestCase):
    def setUp(self):
        self.flags = FLAGS.copy()
        self.diag=dict(title_increment=5,upper=2,recipe=1)
        self.arms={p:dict(n=20,positive=16,negative=4,complete=12,strict=11,gap_without_value=4,
                           wrong=0,invalid=0,source_mismatch=0,forbidden_value=0,errors=0,
                           neighbor_errors=0,confirmed_structure=0) for p in ARMS}
        self.arms[PATH]["complete"]=13

    def verdict(self):
        return decision(self.diag,self.arms,self.flags)

    def test_A(self):
        self.assertEqual(self.verdict()["recommendation"],"A")
        for field,value in (("upper",3),("title_increment",4)):
            self.assertFalse(decision({**self.diag,field:value},self.arms,self.flags)["triggered"]["A"])
        for field,value in (("complete",12),("strict",10),("invalid",1),("forbidden_value",1),
                            ("gap_without_value",3),("errors",1)):
            test=deepcopy(self.arms)
            test[PATH][field]=value
            self.assertFalse(decision(self.diag,test,self.flags)["blind_title_gain"])

    def test_B_requires_dual_and_no_truncation(self):
        self.diag.update(title_increment=1,recipe=4,upper=4)
        self.assertEqual(self.verdict()["recommendation"],"B")
        self.diag["recipe"]=3
        self.assertEqual(self.verdict()["recommendation"],"hold")
        r=dict(stage="both_missed",same_pool=True,following=True,missing_heading=True,
               size_ok=True,anchors_in_body=True,intact=True)
        self.assertTrue(qualify(r)["vector_recipe_candidate"])
        for key in r:
            self.assertFalse(qualify({**r,key:False})["vector_recipe_candidate"])

    def test_C_majority_and_conflicts(self):
        self.arms[PATH]["confirmed_structure"]=2
        self.assertFalse(self.verdict()["triggered"]["C"])
        self.arms[PATH]["confirmed_structure"]=3
        self.assertEqual(self.verdict()["recommendation"],"hold")
        self.diag["title_increment"]=1
        self.assertEqual(self.verdict()["recommendation"],"C")
        self.flags["adjacent_steps"]=False
        self.assertFalse(self.verdict()["triggered"]["C"])
        self.assertFalse(self.verdict()["auto_deploy"])

    def test_profile_isolation(self):
        old=asdict(PROFILES["p28-answer"])
        for p,f in (("gap","gap_only"),("table","table_kv"),("steps","adjacent_steps")):
            self.assertEqual(asdict(PROFILES["p29-"+p]),{**old,f:True})
        conf=configure(self.flags)
        self.assertEqual({**asdict(conf[RAW]),"heading_view":"path2"},asdict(conf[PATH]))
        self.assertEqual(PROFILES["p29-raw"],PROFILES["p27-manual"])
        self.assertNotIn(RAW,PROFILES)

    def test_milvus_pk_and_weighted_cut(self):
        r=inspect_pool({},7,[9],[{"id":9}],[{"pk":7}],[{"entity":{"pk":9}}])
        self.assertEqual(r["stage"],"weighted_cut")
        self.assertTrue(r["same_order"])
        self.assertEqual(r["sparse_rank"],1)

    def test_summary_has_no_details(self):
        rows=[dict(profile=p,code=i,positive=i<16,strict=False,table_cut=True,
                   multi_hop=True,private="do-not-output") for i in range(20) for p in ARMS]
        summary=summarize(rows,20)
        self.assertEqual(summary[RAW]["confirmed_structure"],16)
        self.assertNotIn("do-not-output",str(summary))
        with self.assertRaises(ValueError):
            summarize(rows[:-1],20)

    def test_long_is_not_sufficient(self):
        catalog={"v":{7:dict(content="说明"*800+"目标值")}}
        case=dict(kind="heading",gold=[dict(pk=7,version="v",terms=["目标值"])])
        result=dict(context_chunks=[])
        checks=structural(case,result,catalog,{})
        self.assertTrue(checks["large_body"])
        self.assertFalse(checks["context_cut"] or checks["multi_hop"] or checks["table_cut"])
        result["context_chunks"]=[dict(pk=7,context_truncated=True,text="说明")]
        self.assertTrue(structural(case,result,catalog,{})["context_cut"])


class ModelBoundary(unittest.TestCase):
    def test_table_uses_true_model_boundary(self):
        text="<table><tr><td>"+"安装步骤 "*1250+"目标值</td></tr></table>"
        catalog={"v":{7:dict(content=text)}}
        case=dict(kind="table",gold=[dict(pk=7,version="v",terms=["目标值"])])
        docs=[dict(pk=7,source_type="milvus",source="local",title="",text=text)]
        with patch.dict(PROFILES,configure(FLAGS.copy())),use_query_profile(PATH):
            checks=structural(case,dict(context_chunks=[]),catalog,{7:[("设备",docs)]})
            self.assertTrue(checks["table_cut"])

if __name__=="__main__":
    unittest.main()
