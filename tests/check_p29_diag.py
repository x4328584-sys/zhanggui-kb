"""P29/05 边界与诊断一致性测试。无网络，无模型，仅读取本地冻结输出。"""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kb.eval.manual_audit import phase29_diag as diag


def chunk(i, body=None, *, section=1, heading="操作", device="A",pk=None,version="a"):
    key=pk if pk is not None else i
    return dict(pk=key,source_type="milvus",item_name=device,collection_name="offline",file_title="test",
                import_version=version*32,text=body or f"{i}. 操作",evidence_id="t"+str(key),
                metadata=dict(item_document_id="doc",section_index=section,index=i,
                              headings=[heading] if heading else []))


class DiagnosticTests(unittest.TestCase):
    def test_title_availability(self):
        docs=[chunk(1,"正文",heading=""),chunk(2,"操作"),
              chunk(3,"正文"),dict(chunk(4,"正文"),section_path="操作")]
        out=diag.statistics(docs)
        self.assertEqual([out[k] for k in ("heading_missing","leaf_in_text","leaf_not_shown",
                                            "leaf_appended")],[1,1,1,1])
        self.assertFalse(diag.classify(chunk(1,heading="设置默认打开目录"))["toc_leaf"])
        self.assertTrue(diag.classify(chunk(1,heading="目 录"))["toc_leaf"])
        self.assertTrue(diag.classify(chunk(1,body="A....1 B....2 C....3"))["toc_body_pattern"])

    def test_one_hop_and_no_mutation(self):
        series=[chunk(i) for i in (1,2,3,4)]
        before=deepcopy(series)
        with patch.object(diag.ctx,"_fetch",side_effect=AssertionError("network")):
            result,row=diag.diagnose([series[1]],diag.make_index(series),{1,2,3,4})
        self.assertEqual(series,before)
        self.assertEqual([d["pk"] for d in result],[2,1,3])
        self.assertEqual(row["gold_added"],2)
        self.assertEqual(row["gold_missing"],{"not_attempted":1})
        self.assertEqual(row["edges"],{"added":2})

    def test_version_item_section_boundaries(self):
        a=chunk(1)
        candidates=[chunk(2,pk=4,device="Other"),chunk(2,pk=5,version="b"),chunk(2,section=3)]
        out,row=diag.diagnose([a],diag.make_index([a,*candidates]),{2})
        self.assertEqual(len(out),1)
        self.assertEqual(row["edges"],{"no_adjacent_index":1,"different_section":1})
        self.assertEqual(row["gold_missing"],{"different_section":1})

    def test_duplicate_neighbor_is_not_resolved_by_first_match(self):
        a=chunk(1)
        out,row=diag.diagnose([a],diag.make_index([a,chunk(2),chunk(2,pk=3)]),set())
        self.assertEqual(len(out),1)
        self.assertEqual(row["edges"]["ambiguous"],1)

    def test_seed_and_budget_reasons(self):
        a=chunk(1)
        docs=[a,chunk(2)]
        index=diag.make_index(docs)
        self.assertEqual(diag.trace([a],index,single=1)[2]["single_limit"],1)
        self.assertEqual(diag.trace([a],index,budget=len(a["text"])+1)[2]["remaining_budget"],1)
        self.assertEqual(diag.trace([a],index,budget=len(a["text"]))[1]["initial_budget"],1)
        self.assertEqual(diag.trace(docs,index)[2]["already_selected"],2)
        self.assertEqual(diag.trace([chunk(i) for i in range(10)],index)[1]["initial_cap"],10)
        seeds=[chunk(3,"正文"),chunk(4,heading="索引"),
               dict(a,context_truncated=True),dict(chunk(6),metadata={})]
        self.assertEqual(diag.trace(seeds,index)[1],
                         {"no_signal":1,"toc_path":1,"truncated":1,"no_locator":1})

    def test_unmatched_structure(self):
        self.assertEqual(diag.edge_reason(chunk(1),chunk(2,body="3. 下一处")),"step_number")
        self.assertEqual(diag.edge_reason(chunk(1),chunk(2,body="步骤2 下一处")),"step_style")
        self.assertEqual(diag.edge_reason(chunk(1),chunk(2,body="正文")),"no_step_pair")
        a,b=chunk(1),chunk(2)
        a["metadata"]["parent_source_chunk_id"]="parent"
        self.assertEqual(diag.edge_reason(a,b),"repair_not_consecutive")
        t="<table><tr><td>甲</td><td>乙</td></tr></table>"
        self.assertEqual(diag.edge_reason(chunk(1,t),chunk(2,t)),"added")
        self.assertEqual(diag.edge_reason(chunk(1,t),chunk(2,t.replace("td","th"))),"table_unmatched")

    def test_missing_annotations(self):
        a=chunk(1,"正文")
        docs={1:a,2:chunk(2),3:chunk(3),4:chunk(4,device="B")}
        stage,dist=diag.missing_positions([a],[a],[1,2],set(docs),docs)
        self.assertEqual(stage,{"in_pool_not_kept":1,"outside_pool":2})
        self.assertEqual(dist,{"adjacent_not_eligible":1,"outside_one_hop":1,"no_seed_in_file":1})
        self.assertEqual(diag.missing_positions([],[],[],{1},docs)[1],{"no_seed":1})

    def test_divergent_offline_fetch_detected(self):
        a,b=chunk(1),chunk(2)
        with patch.object(diag,"local_fetch",return_value=[]),self.assertRaises(ValueError):
            diag.diagnose([a],diag.make_index([a,b]),{2})

    def test_existing_summary_if_present(self):
        if not (diag.OUT/"summary.json").exists():
            self.skipTest("先运行只读诊断")
        report=json.loads((diag.OUT/"summary.json").read_text(encoding="utf8"))
        self.assertEqual(report["versions"],81)
        self.assertEqual(report["overall"]["cases"],94)
        for g in [*report["groups"].values(),report["overall"]]:
            self.assertEqual(g["cases"],g["empty"]+g["no_eligible"]+g["eligible_no_add"]+g["expanded_cases"])
            self.assertEqual(sum(g["seeds"].values()),g["primary"]["chunks"])
            self.assertEqual(sum(g["edges"].values()),g["seeds"].get("eligible",0)*2)
            self.assertEqual(g["final"]["chunks"],g["primary"]["chunks"]+g["added"])
            for k in ("gold_missing","missing_stage","missing_distance"):
                self.assertEqual(sum(g[k].values()),g["gold_n"]-g["gold_before"]-g["gold_added"])


if __name__=="__main__":
    unittest.main()
