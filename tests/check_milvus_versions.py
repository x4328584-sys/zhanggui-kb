"""版本发布离线故障注入；不连接外部服务。"""
from copy import deepcopy
from dataclasses import replace
import importlib
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from langgraph.graph import StateGraph, START, END
from kb.import_process.item_services import ItemRecognitionConfig, load_item_config
from kb.import_process.milvus_auto_import import auto_chunk_schema
from kb.milvus_versions import VersionRegistry
from kb.milvus_client import build_hybrid_search_requests, hybrid_search
from state import WorkflowState
from pymilvus.grpc_gen import schema_pb2
entry = importlib.import_module("kb.import_process.node_import_milvus")
check = TestCase()
settings = ItemRecognitionConfig(embedding_backend="bge_m3", embedding_dimension=1024,
                                 milvus_uri="http://test.invalid:19530", milvus_chunk_batch_size=1)
state = {"task_id":"t-new", "item_name":'商品"A\\型号', "file_title":"文档",
         "chunks":[{"chunk_id":"c"+str(i), "content":"正文"+str(i),
                    "dense_vector":[1.]+[0.]*1023, "sparse_vector":{"7":0.5},
                    "extra":{"nested":True}} for i in range(3)]}


def matches(expr, row):
    """测试小语法解析器：AND/OR/JSON条件，不使用eval。"""
    expr = expr.strip()
    if not expr: return True
    depth, quoted, escaped, closing = 0, False, False, None
    for i, char in enumerate(expr):
        if quoted:
            if escaped: escaped = False
            elif char == "\\": escaped = True
            elif char == '"': quoted = False
            continue
        if char == '"': quoted = True
        elif char == "(": depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0 and closing is None: closing = i
        elif depth == 0:
            for operator in (" or ", " and "):
                if expr.startswith(operator, i):
                    left, right = matches(expr[:i],row), matches(expr[i+len(operator):],row)
                    return (left or right) if operator == " or " else (left and right)
    if expr.startswith("(") and closing == len(expr)-1: return matches(expr[1:-1],row)
    if expr == 'not exists metadata["import_version"]': return "import_version" not in row.get("metadata",{})
    if expr == "item_name in []": return False
    field, value = expr.split(" == ",1)
    actual = row.get("metadata",{}).get("import_version") if field == 'metadata["import_version"]' else row.get(field)
    return actual == json.loads(value)


class MemoryClient:
    def __init__(self):
        self.rows = {1:{"pk":1,"item_name":state["item_name"],"source_chunk_id":"old","task_id":"old","metadata":{}},
                     2:{"pk":2,"item_name":"另一商品","source_chunk_id":"other","task_id":"other","metadata":{}}}
        self.events, self.counter, self.insert_calls = [], 1000, 0
        self.fail_insert = 0
        self.fail_delete = self.bad_receipt = self.bad_schema = False
    def has_collection(self,*args,**kw): self.events.append("environment"); return True
    def describe_collection(self,*args,**kw):
        result = auto_chunk_schema(settings,1024)[0].to_dict()
        if self.bad_schema: result["auto_id"] = False
        return result
    def list_indexes(self,*args,**kw): return ["dense","sparse"]
    def describe_index(self,name,index,**kw):
        return {"field_name":index,"metric_type":"IP","index_type":"AUTOINDEX" if index=="dense" else "SPARSE_INVERTED_INDEX"}
    def load_collection(self,*args,**kw): pass
    def selected(self,expr): return [r for r in self.rows.values() if matches(expr,r)]
    def query_iterator(self,name,filter,**kw):
        iterator=Mock(); iterator.next.side_effect=[[deepcopy(r)] for r in self.selected(filter)]+[[]]
        return iterator
    def query(self,name,filter,output_fields,**kw):
        rows=self.selected(filter)
        return [{"count(*)":len(rows)}] if output_fields==["count(*)"] else deepcopy(rows)
    def delete(self,name,filter,**kw):
        self.events.append("delete")
        if self.fail_delete: raise RuntimeError("PRIVATE-SECRET")
        rows=self.selected(filter)
        for r in rows: del self.rows[r["pk"]]
        return {"delete_count":len(rows)}
    def insert(self,name,data,**kw):
        self.events.append("insert"); self.insert_calls+=1
        if self.insert_calls==self.fail_insert: raise RuntimeError("PRIVATE-SECRET")
        ids=[]
        for row in data:
            check.assertNotIn("pk",row)
            self.counter+=7; self.rows[self.counter]={**deepcopy(row),"pk":self.counter}; ids.append(self.counter)
        return {"insert_count":len(data),"ids":[] if self.bad_receipt else schema_pb2.LongArray(data=ids).data}
    def hybrid_search(self,**kw):
        check.assertEqual(kw["consistency_level"],"Strong")
        check.assertEqual(kw["reqs"][0].expr,kw["reqs"][1].expr)
        return [[{"pk":row["pk"], "distance":1.0,
                  "entity":{key:deepcopy(row[key]) for key in kw["output_fields"] if key in row}}
                 for row in self.selected(kw["reqs"][0].expr)[:kw["limit"]]]]


def active_ids(registry,client):
    with registry.search_filter() as expr: return {r["pk"] for r in client.selected(expr)}


def run_checks():
    passed=[]
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)
        def setup(label):
            conf=replace(settings,milvus_version_db=str(root/(label+".sqlite3")))
            client=MemoryClient(); registry=VersionRegistry(conf); registry.bootstrap(client)
            return conf,client,registry
        conf,client,registry=setup("success")
        before=deepcopy(state)
        first=entry.node_import_milvus(state,settings=conf,output_dir=temp,client=client)
        check.assertNotIn("delete",client.events)
        check.assertEqual(active_ids(registry,client),set(first["chunk_storage_record_ids"])|{2})
        check.assertIn(1,client.rows); check.assertEqual(state,before)
        check.assertEqual(json.loads(first["chunk_json_path"].read_text(encoding="utf-8"))["milvus_import_status"],"prepared")
        second=entry.node_import_milvus({**state,**first},settings=conf,output_dir=temp,client=client)
        check.assertEqual(len(client.rows),8)
        check.assertEqual([c["chunk_id"] for c in second["chunks"]],["c0","c1","c2"])
        check.assertTrue(all(type(c["pk"]) is int for c in second["chunks"]))
        check.assertEqual(active_ids(registry,client),set(second["chunk_storage_record_ids"])|{2})
        check.assertEqual([c["source_chunk_id"] for c in second["chunks"]],["c0","c1","c2"])
        check.assertEqual(registry.cleanup(client),0)
        passed.append("版本发布、重复导入、新旧共存、源编号和AutoID绑定、输入不变、未到期不清理")

        for mode in ("second_batch","receipt","backup","publish","schema"):
            conf,client,registry=setup(mode)
            client.fail_insert=2 if mode=="second_batch" else 0
            client.bad_receipt=mode=="receipt"; client.bad_schema=mode=="schema"
            from contextlib import nullcontext
            patcher=patch.object(entry,"save_import_backup",side_effect=OSError("PRIVATE-SECRET")) if mode=="backup" else (
                patch.object(VersionRegistry,"publish",side_effect=RuntimeError("PRIVATE-SECRET")) if mode=="publish" else nullcontext())
            with patcher,check.assertRaises(ValueError) as caught:
                entry.node_import_milvus(state,settings=conf,output_dir=temp,client=client)
            check.assertNotIn("PRIVATE-SECRET",str(caught.exception))
            check.assertEqual(active_ids(registry,client),{1,2})
            check.assertIn(1,client.rows); check.assertNotIn("delete",client.events)
            if mode=="second_batch": check.assertEqual(client.insert_calls,2); check.assertEqual(len(client.rows),3)
        passed.append("第二批失败、回执错误、备份失败、发布失败、Schema失败均保留旧版")

        conf,client,registry=setup("cas")
        a,b=registry.begin(state["item_name"]),registry.begin(state["item_name"])
        registry.publish(a,root/"backup.json")
        with check.assertRaises(ValueError): VersionRegistry(conf).publish(b,root/"backup.json")
        registry.fail(a); registry.publish(a,root/"backup.json")
        with registry.transaction() as db:
            check.assertEqual(db.execute("SELECT status FROM versions WHERE version=?",(a,)).fetchone()[0],"active")
        passed.append("跨连接CAS冲突、发布重试、fail不撤销已提交版本")

        conf,client,registry=setup("atomic_commit")
        candidate=registry.begin(state["item_name"])
        with registry.transaction("IMMEDIATE") as db:
            db.execute("CREATE TRIGGER fail_pointer BEFORE UPDATE ON active BEGIN SELECT RAISE(ABORT,'test_failure'); END")
        import sqlite3
        with check.assertRaises(sqlite3.IntegrityError): registry.publish(candidate,root/"backup.json")
        check.assertEqual(active_ids(registry,client),{1,2})
        with registry.transaction() as db:
            check.assertEqual(db.execute("SELECT status FROM versions WHERE version=?",(candidate,)).fetchone()[0],"staging")
            check.assertEqual(db.execute("SELECT count(*) FROM versions WHERE status='retired'").fetchone()[0],0)
        passed.append("SQLite事务内部指针更新失败时，候选激活和旧版退役一起回滚")

        conf,client,registry=setup("gc")
        current=entry.node_import_milvus(state,settings=conf,output_dir=temp,client=client)
        with registry.transaction("IMMEDIATE") as db:
            db.execute("UPDATE versions SET changed=? WHERE status='retired'",(time.time()-7200,))
        client.fail_delete=True
        with check.assertRaises(RuntimeError): registry.cleanup(client)
        check.assertEqual(active_ids(registry,client),set(current["chunk_storage_record_ids"])|{2})
        client.fail_delete=False
        done,started=threading.Event(),threading.Event()
        outcome=[]
        def clean():
            started.set()
            try: outcome.append(registry.cleanup(client))
            finally: done.set()
        with registry.search_filter():
            worker=threading.Thread(target=clean); worker.start(); started.wait(1)
            check.assertFalse(done.wait(.15))
        worker.join(5); check.assertFalse(worker.is_alive()); check.assertEqual(outcome,[1])
        check.assertNotIn(1,client.rows); check.assertIn(2,client.rows)
        passed.append("清理失败可重试、到期回收、其他商品和当前版保留、在途查询锁保护")

        reqs=build_hybrid_search_requests(state["chunks"][0]["dense_vector"],{"7":.5},dense_params={"metric_type":"IP"},
            expr='source_chunk_id == "c0"',limit=5)
        hits=hybrid_search(client,conf.milvus_chunk_collection,reqs,version_settings=conf)
        check.assertEqual(len(hits[0]),1); check.assertEqual(reqs[0].expr,'source_chunk_id == "c0"')
        check.assertEqual(set(hits[0][0]['entity']), {'pk','file_title','item_name','content'})
        explicit=hybrid_search(client,conf.milvus_chunk_collection,reqs,version_settings=conf,
                               output_fields=['source_chunk_id'])
        check.assertEqual(set(explicit[0][0]['entity']), {'source_chunk_id'})
        lost=replace(conf,milvus_version_db=str(root/"lost.sqlite3"))
        with check.assertRaises(ValueError): VersionRegistry(lost).bootstrap(client)
        check.assertIsNone(hybrid_search(client,lost.milvus_chunk_collection,reqs,version_settings=lost))
        passed.append("两路自动过滤且原请求不变、丢失版本表拒绝无过滤查询")

        for mode in ("dimension","sparse","nan","duplicate","partial"):
            invalid=deepcopy(state)
            if mode=="dimension": invalid["chunks"][-1]["dense_vector"]=[1.]
            elif mode=="sparse": del invalid["chunks"][-1]["sparse_vector"]
            elif mode=="nan": invalid["chunks"][-1]["dense_vector"][0]=float("nan")
            elif mode=="duplicate": invalid["chunks"][-1]["chunk_id"]="c0"
            else: invalid["chunk_embedding_status"]="partial"
            client=MemoryClient()
            with check.assertRaises(ValueError): entry.node_import_milvus(invalid,settings=conf,output_dir=temp,client=client)
            check.assertEqual(client.events,[])
        passed.append("全量预检在远程写入前阻断非法切片")

        conf,client,registry=setup("graph")
        graph=StateGraph(WorkflowState)
        graph.add_node("store",lambda s:entry.node_import_milvus(s,settings=conf,output_dir=temp,client=client))
        graph.add_edge(START,"store"); graph.add_edge("store",END)
        result=graph.compile().invoke(state)
        check.assertEqual(result["task_id"],state["task_id"]); check.assertEqual(result["milvus_import_status"],"complete")
        check.assertTrue(result["milvus_import_version"])
        old_visible=active_ids(registry,client)
        client.fail_insert=client.insert_calls+2
        downstream=Mock(return_value={})
        failed_graph=StateGraph(WorkflowState)
        failed_graph.add_node("store",lambda s:entry.node_import_milvus(s,settings=conf,output_dir=temp,client=client))
        failed_graph.add_node("next",downstream)
        failed_graph.add_edge(START,"store"); failed_graph.add_edge("store","next"); failed_graph.add_edge("next",END)
        with check.assertRaises(ValueError): failed_graph.compile().invoke(state)
        downstream.assert_not_called()
        check.assertEqual(active_ids(registry,client),old_visible)
        check.assertEqual(load_item_config({"MILVUS_VERSION_RETENTION_SECONDS":"7200"}).milvus_version_retention_seconds,7200)
        with check.assertRaises(ValueError): replace(conf,milvus_version_retention_seconds=0)
        passed.append("LangGraph局部合并、失败阻止下游且保留旧版、配置读取及保留时限验证")
    for item in passed: print("PASS:",item)
    print("PASS groups:",len(passed))


if __name__=="__main__": run_checks()

