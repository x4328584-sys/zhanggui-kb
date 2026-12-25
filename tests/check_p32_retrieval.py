"""P32 同节编号表。合成证据和替身评分，无模型、网络或手册依赖。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.query_process import manual_context as ctx
from app.query_process.agent.nodes import node_rerank as rank
from app.query_process.numbered_table import numbered_table, requested_number
from app.query_process.tuning import use_query_profile

QUESTION = "图中标号 ８ 对应什么？"
PICTURE = "![示意图](local)"
TABLE = "<table><tr><td>7</td><td>甲</td></tr><tr><td>8</td><td>乙</td></tr></table>"


def doc(index, text, **attrs):
    row = dict(source_type="milvus", source="local", pk=index, doc_id=index, chunk_id=index,
               source_chunk_id=str(index), item_name="样品", import_version="a"*32,
               file_title="手册", title="手册", collection_name="collection", text=text, content=text,
               evidence_id=f"milvus:collection:{index}", metadata=dict(section_index=2,
               index=index, item_document_id="sample", batch_document_key="one"))
    return dict(row, **attrs)


class TestNumberedTable(unittest.TestCase):
    def test_anchor(self):
        for q in (QUESTION, "编号：8是哪个？", "面板上 8 号"):
            self.assertEqual(requested_number(q), "8")
        for q in (None, "电源 8 V", "8号电池", "图中 8 cm", "图中8毫米", "图中0.5", "X-8号", "编号8900",
                  "标号8和9", "图上 8 和 9 号", "编号8与编号9", "分别查编号8", "两款的编号8"):
            self.assertIsNone(requested_number(q), q)

    def test_exact_unique_label(self):
        self.assertTrue(numbered_table(TABLE, "8"))
        for body in (TABLE.replace(">8<", ">18<"), TABLE.replace(">8<", ">7<"),
                     TABLE.replace(">8<", ">6<"), TABLE.replace("乙", " "), TABLE+TABLE,
                     TABLE.replace(">8<", ">8千克<"), "8"):
            self.assertFalse(numbered_table(body, "8"))

    def invoke(self, profile="p32-retrieval", question=QUESTION, items=("样品",), hits=None,
               score=.925, image=PICTURE, extra=None, error=None):
        docs = [doc(1, "文字证据"), doc(3, image), doc(4, PICTURE)]
        if extra:
            docs.append(extra)
        state = dict(original_query=question, rewritten_query=QUESTION,
                     item_names=list(items), rrf_chunks=docs)
        original = deepcopy(state)
        first = [.95, .92, .18] + ([.13] if extra else [])
        with use_query_profile(profile), patch.object(ctx, "_fetch", side_effect=error, return_value=(
                hits if hits is not None else [doc(5, TABLE)])) as fetch, patch.object(
                rank, "score_pairs", side_effect=[first, [score]]) as scorer, patch.object(rank, "load_reranker_config"):
            result = rank.node_rerank(state)
        self.assertEqual(state, original)
        kept = result["reranked_docs"]
        self.assertEqual([d["pk"] for d in kept], [d["pk"] for d in result["reranked_chunks"]])
        return [d["pk"] for d in kept], fetch.call_count, scorer.call_count

    def test_metadata_projection(self):
        from app.query_process.agent.nodes.node_search_embedding import normalize_search_hits
        d = doc(3, PICTURE)
        d["metadata"].update(import_version=d["import_version"], ignored="额外字段")
        hits = [[dict(id=3, distance=.8, entity=d)]]
        for name in ("p31-scope", "p32-retrieval"):
            with use_query_profile(name):
                chunk, = normalize_search_hits(hits, "collection", ["样品"])
            if name == "p31-scope":
                self.assertNotIn("metadata", chunk)
            else:
                self.assertEqual(chunk["metadata"], doc(3, PICTURE)["metadata"])

    def test_same_section_one_hop_only(self):
        for p in ("p32-retrieval", "p32-combined"):
            self.assertEqual(self.invoke(profile=p), ([1, 5], 1, 2))
        self.assertEqual(self.invoke(score=.99), ([5, 1], 1, 2))

    def test_old_profiles_unchanged(self):
        for p in ("p31-scope", "p32-answer", "p32-dialogue", "p26-subject"):
            self.assertEqual(self.invoke(profile=p), ([1, 3], 0, 1))

    def test_no_broadening(self):
        for args in (dict(question="要哪种配件？"), dict(items=()), dict(items=["样品", "乙"]),
                     dict(extra=doc(9, "丙", item_name="丙")), dict(extra=doc(9, TABLE)),
                     dict(image=PICTURE+"原图说明"), dict(extra=doc(9, "乙", import_version="c"*32))):
            self.assertEqual(self.invoke(**args), ([1, 3], 0, 1))

    def test_exact_scope(self):
        for attrs in (dict(import_version="b"*32), dict(item_name="乙"), dict(source="web"),
                      dict(source_chunk_id=""), dict(collection_name="elsewhere"),
                      dict(file_title="乙"), dict(metadata=dict(doc(5, TABLE)["metadata"], section_index=3)),
                      dict(metadata=dict(doc(5, TABLE)["metadata"], item_document_id="other"))):
            self.assertEqual(self.invoke(hits=[doc(5, TABLE, **attrs)]), ([1, 3], 1, 1))

    def test_ambiguous_or_missing(self):
        for hits in ([], [doc(6, TABLE)], [doc(2, TABLE), doc(5, TABLE)], [doc(5, "只有文字")]):
            self.assertEqual(self.invoke(hits=hits), ([1, 3], 1, 1))

    def test_low_score_or_cliff(self):
        for value in (.05, .69, .8, .85):
            self.assertEqual(self.invoke(score=value), ([1, 3], 1, 2))

    def test_read_error_reverts(self):
        self.assertEqual(self.invoke(error=TimeoutError()), ([1, 3], 1, 1))


if __name__ == "__main__":
    unittest.main()
