"""核对事先人工审定的等价组，只读本地手册。"""
from copy import deepcopy
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kb.eval.manual_audit import phase29_equiv as audit


class TestEquivalence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases={c["id"]:c for f in audit.SEALS for c in audit.read(audit.HERE/f)["cases"]}
        paths={v:p for v,_,p in audit.active()}
        cls.sources={}
        for code in ("C3","T6","S06","S2","S03","H1"):
            version=cls.cases[code]["version"]
            cls.sources[code]={d["pk"]:d for d in audit.backup(paths[version])}

    def record(self,code,numbers):
        docs=[]
        rows=self.sources[code]
        for n in numbers:
            d,=[r for r in rows.values() if r["index"]==n]
            docs.append(dict(d,text=d["content"].strip()))
        return dict(answer="".join(f"[{i}]" for i in range(1,len(docs)+1)),context_chunks=docs)

    def evaluate(self,code,numbers):
        return audit.assess(self.cases[code],self.record(code,numbers),self.sources[code])

    def test_c3_other_operations_are_not_equivalent(self):
        for n in ([101],[109],[101,109]):
            self.assertFalse(self.evaluate("C3",n)["equiv_complete"])
        self.assertTrue(self.evaluate("C3",[105])["original_complete"])

    def test_other_mode_and_other_heading(self):
        self.assertFalse(self.evaluate("S2",[99,100])["equiv_complete"])
        self.assertFalse(self.evaluate("H1",[171])["equiv_complete"])

    def test_correct_alternative_and_original_independence(self):
        result=self.evaluate("T6",[89])
        self.assertTrue(result["equiv_all_sources_cited"])
        self.assertFalse(result["original_complete"])

    def test_multiple_points(self):
        result=self.evaluate("S06",[663])
        self.assertTrue(result["equiv_all_sources_cited"])
        self.assertEqual(result["extra_points"],2)
        self.assertFalse(self.evaluate("S06",[49,53])["equiv_complete"])

    def test_all_groups_and_visible_guard(self):
        self.assertFalse(self.evaluate("S03",[49])["equiv_complete"])
        self.assertTrue(self.evaluate("S03",[16,49])["equiv_complete"])
        result=self.record("S03",[16,49])
        d=result["context_chunks"][1]
        d["text"]=d["text"].split("50张")[0]+"50张"
        self.assertFalse(audit.assess(self.cases["S03"],result,self.sources["S03"])["equiv_complete"])

    def test_invalid_markers(self):
        for answer in ("[M1]","[1]","[1][2][3]"):
            result=dict(self.record("S03",[16,49]),answer=answer)
            self.assertFalse(audit.assess(self.cases["S03"],result,self.sources["S03"])["equiv_all_sources_cited"])

    def test_source_and_question_boundaries(self):
        original=self.record("T6",[89])
        for key in ("import_version","source_chunk_id","item_name"):
            changed=deepcopy(original)
            changed["context_chunks"][0][key]="invalid"
            with self.assertRaises(ValueError):
                audit.assess(self.cases["T6"],changed,self.sources["T6"])
        with self.assertRaises(ValueError):
            audit.assess(dict(self.cases["T6"],query="different"),original,self.sources["T6"])
        d=original["context_chunks"][0]
        self.assertFalse(audit.same_manual(d,dict(d,source_file_sha256="different")))

    def test_all_archives(self):
        with patch.object(socket.socket,"connect",side_effect=AssertionError("禁止联网")):
            summary=audit.audit_all()
        self.assertEqual(summary["summary"],dict(groups=57,reviewed=19,candidates=71,accepted=21))
        for dataset in summary["sets"].values():
            for p in ("p26-subject","p27-manual"):
                row=dataset[p]
                self.assertFalse(row["unverified"])
                self.assertGreaterEqual(row["equiv"],row["original"])
        self.assertEqual(summary["sets"]["cases.json"]["p27-manual"]["recovered"],["S06"])


if __name__=="__main__":
    unittest.main()
