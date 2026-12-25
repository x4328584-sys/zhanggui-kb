"""P29 章节实验的输入隔离、截断与账本。单测无需模型或网络。"""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.query_process import manual_ranking as mr
from app.query_process.tuning import PROFILES, use_query_profile
from kb.eval.manual_audit import phase29_rank as trial
from kb.eval.manual_audit import phase29_rank_report as report


def doc(i=1, body="使用说明", headings=("概述","设置","连接")):
    return dict(pk=i, item_name="机型 A1", metadata=dict(headings=list(headings)),
                text=body, title="手册", source="local", source_type="milvus")


class Tokenizer:
    def encode(self,q,t):
        return SimpleNamespace(ids=list(q+t))


def view(d, mode="path2", limit=100):
    original = d["title"]+"\n"+d["text"]
    with patch.object(mr,"_tokenizer",return_value=Tokenizer()):
        return mr.section_texts("问", [d], [original], SimpleNamespace(
            max_length=limit, model_path="dummy"), mode)[0]


class RankTests(unittest.TestCase):
    def test_missing_leaf_no_keyword(self):
        d=doc()
        self.assertEqual(view(d,"leaf"), "手册\n连接\n使用说明")
        self.assertEqual(view(d),"手册\n设置 > 连接\n使用说明")
        self.assertEqual(view(doc(body="连接方式")), "手册\n设置\n连接方式")
        self.assertEqual(view(doc(body="连接方式"),"leaf"),"手册\n连接方式")
        self.assertEqual(view(dict(d,title="设置手册")), "设置手册\n连接\n使用说明")
        self.assertEqual(view(doc(body="设置与连接")), "手册\n设置与连接")

    def test_no_truncation_and_no_mutation(self):
        d=doc()
        before=deepcopy(d)
        size=len("问手册\n连接\n使用说明")
        self.assertEqual(view(d,limit=size),"手册\n连接\n使用说明")
        self.assertEqual(view(d,limit=size-1),"手册\n使用说明")
        self.assertEqual(view(d,limit=1),"手册\n使用说明")
        self.assertEqual(d,before)

    def test_skip_untrusted_or_broken_input(self):
        for d in (dict(doc(),source_type="web"),dict(doc(),source="web"),dict(doc(),metadata=None),
                  doc(headings=(None,"a\nb")),doc(headings=("", "https://x.test"))):
            self.assertEqual(view(d), "手册\n使用说明")
        with patch.object(mr,"_tokenizer",side_effect=OSError):
            self.assertEqual(mr.section_texts("问",[doc()],["原文"],SimpleNamespace(
                 model_path="dummy"),"leaf"),["原文"])

    def test_profiles_and_extra_pairs_isolation(self):
        d=doc()
        before=deepcopy(d)
        for name, expected in (("p26-subject","手册\n使用说明"),("p27-manual","手册\n使用说明"),
                               ("p29-raw","手册\n使用说明"),("p29-leaf","手册\n连接\n使用说明"),
                               ("p29-path2","手册\n设置 > 连接\n使用说明")):
            cfg=SimpleNamespace(model_path="dummy",max_length=100)
            scores=[.1,.2] if PROFILES[name].table_views else [.1]
            with use_query_profile(name),patch.object(mr,"_tokenizer",return_value=Tokenizer()), \
                    patch("app.query_process.manual_tables.extra_pairs",return_value=[(0,"固定窗口")]), \
                    patch.object(trial.rank,"score_pairs",return_value=scores) as score:
                out=trial.rank.score_documents("机型 A1, 请告诉我", [d], cfg)
                score.assert_called_once_with("机型 A1, 请告诉我",
                    [expected]+(["固定窗口"] if len(scores)>1 else []),cfg)
                self.assertEqual(out[0],dict(doc=before,score=max(scores)))
                self.assertEqual(d,before)
        for name in trial.VIEWS:
            self.assertEqual(PROFILES["p29-"+name],replace(PROFILES["p27-manual"],heading_view=name))

    def test_drop_floor_constraint_and_cap(self):
        policy = replace(PROFILES["p29-raw"], local_cap=3)
        ranked = [dict(doc=doc(k),score=value) for k,value in enumerate([.98,.88,.81,.75,.08,.05])]
        with patch.object(trial.rank,"constrain_local",return_value=ranked[:-1]):
            trace,cut=trial.first_cut(ranked, "问", [],policy,list(range(6)))
        self.assertEqual([t["reason"] for t in trace],
                         ["kept","score_drop","score_drop","cap","floor","constraint"])
        self.assertEqual(cut["stop"],1)
        self.assertAlmostEqual(cut["gap"],.10)

    def test_report_seven_and_new_loss(self):
        row=dict(group="check", code="1",gold=[1,2],seven=[1],
                 raw=dict(kept=[2],final=[2]), path2=dict(kept=[1],final=[1,2]))
        delta=report.delta([row],"raw","path2")
        self.assertEqual(delta["kept"]["seven_gained"],1)
        self.assertEqual(delta["kept"]["lost"],1)
        self.assertEqual(delta["kept"]["net"],0)
        self.assertEqual(delta["final"]["cases_net"],1)
        self.assertEqual(delta["final"]["net"],1)

    @unittest.skipUnless((trial.OUT/"cases.json").is_file(), "无本机冻结输出")
    def test_frozen_inputs_and_accounting(self):
        rows=json.loads((trial.OUT/"cases.json").read_text("utf8"))
        self.assertEqual(len(rows),94)
        self.assertEqual(len(report.seven(rows)),7)
        for row in rows:
            for view_name in trial.VIEWS:
                arm=row[view_name]
                trace=arm["trace"]
                self.assertEqual([t["pk"] for t in sorted(trace,key=lambda t:t["pool_rank"])],row["pool"])
                self.assertEqual(arm["kept"],[t["pk"] for t in trace if t["reason"]=="kept"])
                self.assertFalse(any(t["changed"] for t in row["raw"]["trace"]))
        result=report.metrics(rows)
        self.assertEqual(result["arms"]["history"]["final"]["gold"],96)
        self.assertEqual(result["arms"]["history"]["final"]["complete"],74)
        for view_name in ("path2","leaf"):
            change=result["changes"]["raw_to_"+view_name]["final"]
            self.assertEqual(change["net"],result["arms"][view_name]["final"]["gold"]
                             -result["arms"]["raw"]["final"]["gold"])


if __name__=="__main__":
    unittest.main()
