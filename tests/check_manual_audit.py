"""Offline invariants for the read-only manual audit and paired replay."""
import json
from pathlib import Path
import unittest

from kb.eval.manual_audit.catalog import fetch, fingerprint, manifest, ref
from kb.eval.manual_audit.features import adjacent, analyze, pictures, structure
from kb.eval.manual_audit.compare import assemble, measure
from kb.eval.manual_audit.probe import SEAL
from kb.eval.manual_audit.table_probe import additional_views


def sample(idx=0, **changes):
    c = dict(pk=idx+1, index=idx, source_chunk_id=f"c{idx}", section_index=0,
             file_title="manual", content=f"第{idx}片", import_version="a"*32,
             item_document_id="d", item_name="test", heading_path=[dict(title="甲")],
             batch_document_key="f", oversized=False, source_file_sha256=None,
             parent_source_chunk_id=None, repair_part_count=None, repair_part_index=None)
    return {**c, **changes}


class Enc:
    def __init__(self, t):
        self.ids = t

    def encode_batch(self, texts):
        return [self.encode(*t) if isinstance(t, tuple) else self.encode(t) for t in texts]

    def encode(self, *t):
        return Enc("".join(t))


def process(cs):
    return analyze(cs, Enc(""), Enc(""), 2048, 1024)


def expand(cs, seeds, *args, **kw):
    ctx = [dict(pk=str(c["pk"]), chars=len(c["content"])) for c in seeds]
    return assemble(ctx, {c["pk"]: c for c in cs}, {ref(c):c for c in cs}, *args, **kw)


class Audit(unittest.TestCase):
    def test_snapshot_and_pk(self):
        class ReadOnly:
            def query(self, collection, **kw):
                c = sample()
                self.expr = kw["filter"]
                return [dict(metadata=c, document_id="d")]
        api = ReadOnly()
        self.assertEqual(fetch(api, "db", "a"*32, "test", [sample()]), [sample()])
        self.assertIn("import_version", api.expr)
        with self.assertRaises(ValueError):
            fetch(api, "db", "a"*32, "test", [sample(content="changed")])
        with self.assertRaises(ValueError):
            manifest([sample(), sample()])

    def test_images(self):
        self.assertEqual(pictures("![这里显示[选项]菜单](x)")["captioned"], 1)
        self.assertTrue(pictures("![](x)")["image_only"])
        self.assertEqual(pictures("![](x)", "这里有足够多的紧邻图片的文字说明")["isolated"], 0)
        self.assertEqual(pictures("![](x)<img src='a'>")["isolated"], 2)
        self.assertEqual(pictures("<img alt='在设备背部查看按钮'>")["captioned"], 1)

    def test_steps(self):
        for a,b in [("步骤1 开始","步骤2 继续"), ("1. 前项", "2. 后项"), ("（1）操作","（2）结束")]:
            self.assertTrue(process([sample(content=a), sample(1,content=b)])[1]["step_edge"])
        self.assertFalse(process([sample(content="1.2.3"), sample(1,content="2.1 目录")])[1]["step_edge"])
        self.assertFalse(process([sample(content="1. 开始"),sample(1,content="3. 结束")])[1]["step_edge"])

    def test_tables(self):
        self.assertEqual(structure("|a|b|\n|--|--|\n|1|2|")["markdown"],1)
        self.assertEqual(structure("a | b")["markdown"],0)
        self.assertTrue(structure("<tr><td>续</td></tr></table>")["fragment"])
        html = "<table><tr><td>甲</td><td>乙</td></tr></table>"
        self.assertFalse(structure(html)["fragment"])
        self.assertTrue(process([sample(content=html),sample(1,content=html)])[1]["possible_join"])
        cs = [sample(j,content=html,parent_source_chunk_id="parent",repair_part_index=j+1) for j in range(2)]
        r = process(cs)[1]
        self.assertTrue(r["repair_join"])
        self.assertFalse(r["possible_join"])

    def test_headings(self):
        rows = process([sample(),sample(1),sample(2,section_index=1),sample(3,section_index=1,content="甲")])
        self.assertEqual([c["missing_leaf"] for c in rows], [False,True,False,False])
        self.assertEqual([c["ordinal"] for c in rows],[1,2,1,2])

    def test_isolation(self):
        a = sample()
        for k in ("batch_document_key","import_version","item_name","item_document_id","section_index"):
            b = sample(1, **{k:"new"})
            self.assertFalse(adjacent(a,b))
            self.assertEqual(list(expand([a,b],[a],set(),True,"all")),[1])
        self.assertFalse(adjacent(a,sample(2)))

    def test_protection(self):
        cs = [sample(i) for i in range(5)]
        self.assertEqual(expand(cs,[],set(),True,"all"),{})
        docs = expand(cs,cs[1:3],set(),True,"all",limit=6)
        self.assertEqual(list(docs),[2,3])
        self.assertEqual(docs[2],cs[1]["content"])
        self.assertEqual(len(expand(cs,[cs[1]],set(),False,"all")),3)
        self.assertEqual(len(expand(cs,[cs[1]],set(),False,"all",cap=2)),2)
        edges = {(cs[1]["import_version"],"c1")}
        self.assertEqual(list(expand(cs,[cs[1]],edges,False,"signals")),[2,1])

    def test_evidence(self):
        source = {1:sample(),2:sample(1,section_index=1)}
        gold = {1:dict(terms=["第0片"],heading="甲")}
        self.assertFalse(measure({1:"第0片",2:"甲"},source,gold)["complete"])
        self.assertTrue(measure({1:"甲\n第0片"},source,gold)["complete"])
        self.assertFalse(measure({1:"甲"},source,gold)["complete"])

    def test_seal(self):
        d = Path(__file__).resolve().parents[1]/"kb/eval/manual_audit/cases.json"
        suite = json.loads(d.read_text(encoding="utf8"))
        self.assertEqual(fingerprint(suite), SEAL)
        self.assertEqual(len({c["id"] for c in suite["cases"]}), 24)

    def test_table_scoring_views(self):
        html = "<table><tr><td>甲</td><td>乙</td></tr><tr><td>丙</td><td>丁</td></tr></table>"
        fits = lambda text: len(text) <= 11
        windows = additional_views(html,"表\n",fits)
        self.assertEqual(len(windows), 2)
        self.assertTrue(all(map(fits, windows)))
        self.assertIn("甲", windows[0])
        self.assertIn("丁", windows[1])
        self.assertNotIn("甲", windows[1])
        self.assertFalse(additional_views("普通文字"*100,"表\n",fits))
        self.assertFalse(additional_views(html,"表\n",lambda t:True))
        self.assertFalse(additional_views(html,"表\n",lambda t:False))


if __name__ == "__main__":
    unittest.main(verbosity=2)
