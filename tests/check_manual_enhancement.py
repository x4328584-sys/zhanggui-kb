"""P27 integration tests. No model loading, user data or network."""
from copy import deepcopy
import json
import logging
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import AsyncMock, patch

from app.query_process import manual_context as context
from app.query_process.manual_metrics import observe
from app.query_process.agent.nodes import node_answer_output as output
from app.query_process.agent.nodes import node_rerank as rerank
from app.query_process.agent.nodes.node_search_embedding import normalize_search_hits
from app.query_process.manual_tables import table_views
from app.query_process.tuning import use_query_profile
from kb.milvus_versions import _scope, current_versions_readonly


def metadata(idx):
    return dict(item_document_id="doc",batch_document_key="file",source_file_sha256="sha",
                section_index=5,index=idx,headings=["章节", "配网"])


def doc(idx=0, item="A", text=None):
    pk = (10 if item == "A" else 20)+idx
    body = text or f"{idx+1}. 操作"
    return dict(pk=pk,source_type="milvus",source="local",evidence_id=f"milvus:col:{pk}",
                source_chunk_id=f"c{pk}",collection_name="col",import_version="a"*32,
                file_title="manual",title="manual",item_name=item,metadata=metadata(idx),content=body,
                text=body,rerank_score=0.9,context_truncated=False)


def state(*docs):
    return dict(item_names=["A"],original_query="设置",rewritten_query="设置",is_stream=False,
                reranked_docs=list(docs),retrieval_plan={"context_max_chars":1000})


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(use_query_profile("p27-manual"))

    def test_hit_projection_and_opt_in(self):
        raw = dict(metadata(1),import_version="a"*32,secret="private",
                   heading_path=[dict(title="配网",internal="private")])
        hits = [[dict(id=1,distance=.8,entity=dict(item_name="A",file_title="f",content="one",metadata=raw))]]
        result = normalize_search_hits(hits,"col",["A"])[0]
        self.assertEqual(result["metadata"]["headings"],["配网"])
        self.assertNotIn("private",str(result))
        with use_query_profile("p26-subject"),patch.object(context,"_fetch") as unused:
            self.assertNotIn("metadata",normalize_search_hits(hits,"col",["A"])[0])
            self.assertEqual(len(output.select_answer_documents(state(doc()))),1)
            unused.assert_not_called()

    def test_title_and_provenance(self):
        s = state(doc())
        original = deepcopy(s)
        with patch.object(context,"_fetch",return_value=[doc(1),doc(2)]) as call:
            docs = output.select_answer_documents(s)
        call.assert_called_once()
        self.assertEqual(s,original)
        self.assertEqual([d["pk"] for d in docs],[10,11])
        self.assertEqual(docs[0]["text"],s["reranked_docs"][0]["text"])
        prompt = json.loads(output.build_answer_prompt(s,docs)[1]["content"])
        self.assertEqual(prompt["documents"][0]["section_path"],"章节 > 配网")
        self.assertNotIn("metadata",prompt["documents"][0])
        self.assertEqual([c["evidence_id"] for c in output.build_answer_citations(docs)],
                         ["milvus:col:10","milvus:col:11"])

    def test_no_repeat_and_seed_first(self):
        with patch.object(context,"_fetch",return_value=[doc(),doc(1),doc(2)]):
            docs = output.select_answer_documents(state(doc(1),doc()))
        self.assertEqual([d["pk"] for d in docs],[11,10,12])

    def test_unavailable_neighbors_preserve_body(self):
        with patch.object(context,"_fetch",side_effect=TimeoutError("private")):
            docs = output.select_answer_documents(state(doc()))
        self.assertEqual(len(docs),1)
        self.assertEqual(docs[0]["text"],doc()["text"])
        self.assertIn("section_path", docs[0])

    def test_boundary_isolation(self):
        for key in ("section_index","item_document_id","batch_document_key","source_file_sha256",
                    "import_version","file_title","collection_name","item_name","source_type"):
            other=doc(1)
            obj=other["metadata"] if key in other["metadata"] else other
            obj[key]=6 if key=="section_index" else "b"*32
            with self.subTest(key=key),patch.object(context,"_fetch",return_value=[other]):
                self.assertEqual(len(output.select_answer_documents(state(doc()))),1)

    def test_ignore_web_and_missing_locator(self):
        w = dict(doc(),source_type="web",source="web",url="https://example.invalid",metadata=None)
        with patch.object(context,"_fetch") as unused:
            for d in (w,dict(doc(),metadata={}),dict(doc(),context_truncated=True)):
                self.assertEqual(len(context.expand_documents([d],1000,500)),1)
            unused.assert_not_called()

    def test_budget_and_duplicates(self):
        a=doc()
        with patch.object(context,"_fetch",return_value=[doc(1)]):
            self.assertEqual(context.expand_documents([a],len(a["text"]),500),[a])
            self.assertEqual(len(context.expand_documents([a],1000,3)),1)
            self.assertEqual(len(context.expand_documents([doc(i) for i in range(10)],500,500)),10)
        with patch.object(context,"_fetch",return_value=[doc(1),doc(1)]):
            self.assertEqual(len(output.select_answer_documents(state(a))),1)

    def test_only_safe_edges(self):
        for one,two,expected in [("1. 开始","2. 结束",True),("步骤1 加入","步骤2 确认",True),
                                 ("1.1 标题","2.1 标题",False),("1. 开始","3. 继续",False),
                                 ("![1. 图](a)","2. 继续",False),("一段话","第二段",False)]:
            self.assertEqual(context._join(doc(text=one),doc(1,text=two)),expected)
        a,b = doc(),doc(1)
        for i,d in enumerate((a,b),1):
            d["metadata"].update(parent_source_chunk_id="p",repair_part_index=i,repair_part_count=2)
        self.assertTrue(context._join(a,b))
        b["metadata"]["parent_source_chunk_id"]="q"
        self.assertFalse(context._join(a,b))

    def test_table_edge(self):
        x="<table><tr><td>X</td><td>Y</td></tr></table>"
        self.assertTrue(context._join(doc(text=x),doc(1,text=x)))
        self.assertFalse(context._join(doc(text=x),doc(1,text=x.replace("<td>Y</td>",""))))

    def test_multiquery_numbers(self):
        left,right=doc(),doc(item="B")
        for d,q in [(left,"q1"),(right,"q2")]:
            d.update(covered_subquery_ids=[q],subquery_scores={q:.9})
        s=state(left,right)
        s.update(item_names=["A","B"],query_plan=dict(mode="parallel",subqueries=[
            dict(id=q,query="步骤",item_names=[item]) for q,item in (("q1","A"),("q2","B"))]),
            subquery_results={q:dict(status="complete") for q in ("q1","q2")})
        with observe("p27-manual") as meter, \
             patch.object(context,"_fetch",return_value=[doc(1),doc(1,item="B")]) as call:
            docs=output.select_answer_documents(s)
            meter.evidence(docs,"[M1] [1] [3] [3] [2]")
            self.assertEqual(meter.values["neighbors"],2)
            self.assertEqual(meter.values["neighbor_cited"],1)
            self.assertFalse(meter.values["invalid_marker"])
            self.assertIn("neighbor_ms",meter.values)
            meter.evidence(docs,"[5]")
            self.assertTrue(meter.values["invalid_marker"])
        call.assert_called_once()
        self.assertEqual([d["pk"] for d in docs],[10,20,11,21])
        data=output.build_multiquery_evidence(s,docs)
        self.assertEqual([d["evidence_numbers"] for d in data],[[1,3],[2,4]])

    def test_scoring_aggregation(self):
        rows=[doc(),doc(1)]
        old=deepcopy(rows)
        with observe("p27-manual") as meter, \
             patch("app.query_process.manual_tables.extra_pairs",return_value=[(0,"view1"),(0,"view2")]), \
             patch.object(rerank,"score_pairs",return_value=[.1,.5,.95,.8]):
            scores=rerank.score_documents("query",rows,SimpleNamespace())
            self.assertEqual(meter.values,dict(windows=2,raised=1,overtook=1))
        self.assertEqual(rows,old)
        self.assertEqual([r["score"] for r in scores],[.95,.5])
        self.assertEqual([r["doc"]["pk"] for r in scores],[10,11])
        self.assertNotIn("view",str(scores))

    def test_views_only_for_long_html(self):
        html="<table><tr><td>X</td></tr><tr><td>Y</td></tr></table>"
        self.assertEqual(table_views(html,"",lambda t:True),[])
        self.assertEqual(table_views("ordinary","",lambda t:False),[])
        views=table_views(html,"",lambda t:len(t)<=4)
        self.assertEqual(views,["X |","Y |"])
        self.assertFalse(table_views(html*4,"",lambda t:len(t)<=4))
        self.assertFalse(table_views(html,"",lambda t:False))

    def test_version_readonly(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"versions.sqlite"
            cfg=SimpleNamespace(milvus_uri="http://test",milvus_database="db",milvus_chunk_collection="col",
                                milvus_version_db=path)
            scope=_scope(cfg)
            conn=sqlite3.connect(path)
            conn.executescript("CREATE TABLE active (scope,item,version);"
                               "CREATE TABLE versions (scope,item,version,status,legacy);")
            for name, status in (("A","active"),("B","retired")):
                conn.execute("INSERT INTO active VALUES(?,?,?)",(scope,name,name))
                conn.execute("INSERT INTO versions VALUES(?,?,?,?,0)",(scope,name,name,status))
            conn.commit()
            conn.close()
            before=path.read_bytes()
            with current_versions_readonly(cfg) as versions:
                self.assertEqual(versions,{"A":"A"})
            self.assertEqual(before,path.read_bytes())


class AsyncOutput(unittest.IsolatedAsyncioTestCase):
    async def test_no_blocking_event_loop(self):
        original=threading.get_ident()
        workers=[]
        def fetch(_):
            workers.append(threading.get_ident())
            return [doc(1)]
        runtime=SimpleNamespace(context=SimpleNamespace(defer_answer_persistence=True))
        with use_query_profile("p27-manual"),patch.object(context,"_fetch",fetch), \
             patch.object(output,"generate_answer",AsyncMock(return_value="操作[1][2]")):
            ans=await output.node_answer_output(state(doc()),runtime)
        self.assertEqual(len(workers),1)
        self.assertNotIn(original,workers)
        self.assertEqual(len(ans["answer_citations"]),2)
        self.assertFalse(ans["history_assistant_saved"])


if __name__=="__main__":
    logging.disable(logging.CRITICAL)
    unittest.main()
