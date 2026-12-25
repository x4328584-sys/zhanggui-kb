"""实测：复用已有35片双向量，验证失败旧版可查、发布切换和延迟回收。"""
from copy import deepcopy
from dataclasses import replace
import argparse
import json
import math
from pathlib import Path
import sys
import tempfile
import time
import uuid

from dotenv import load_dotenv
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb.import_process.item_services import load_item_config
from kb.import_process.milvus_auto_import import ensure_auto_chunk_collection, prepare_import_chunks
from kb.import_process.node_import_milvus import node_import_milvus
from kb.milvus_client import MilvusClientManager, _sdk_operation
from kb.milvus_versions import VersionRegistry
from kb.milvus_filters import build_milvus_string_eq_filter
from workflow_logging import configure_logging, logger, log_step


class FailSecondInsert:
    """只让第一批真实落库，第二批注入异常；其他方法调用真实客户端。"""
    def __init__(self,client): self.client=client; self.calls=0
    def __getattr__(self,name): return getattr(self.client,name)
    def insert(self,*args,**kwargs):
        self.calls+=1
        if self.calls==2: raise RuntimeError("injected_batch_failure")
        return self.client.insert(*args,**kwargs)


def visible_rows(client,registry,item):
    """通过生效版本快照读取，强一致回读整行用于断言。"""
    with registry.search_filter() as active, _sdk_operation("live_visible_rows"):
        return client.query(registry.settings.milvus_chunk_collection,
            filter=f'({build_milvus_string_eq_filter("item_name",item)}) and ({active})',
            output_fields=["*"],limit=16384,consistency_level="Strong",timeout=registry.settings.timeout)


def search_probes(manager,state,allowed):
    """真实融合检索三片，并检查结果中不存在失败候选或退役版本。"""
    for index in (0,len(state["chunks"])//2,len(state["chunks"])-1):
        chunk=state["chunks"][index]
        reqs=manager.build_hybrid_search_requests(chunk["dense_vector"],chunk["sparse_vector"],
            expr=build_milvus_string_eq_filter("item_name",state["item_name"]),limit=5)
        hits=manager.hybrid_search(reqs,collection_name=manager._settings.milvus_chunk_collection,
                                  output_fields=["pk","source_chunk_id","metadata"])
        if not hits or not hits[0] or not {h["pk"] for h in hits[0]} <= allowed:
            raise AssertionError("Hybrid search leaked inactive data or failed")


@log_step
def run_live(backup:Path,output:Path)->dict:
    """验证真实入库及故障；仅回收自建临时集合中的过期测试版本。"""
    raw=backup.read_bytes(); original=json.loads(raw.decode("utf-8"))
    settings=load_item_config()
    manager=MilvusClientManager(settings)
    isolated=replace(settings,milvus_chunk_collection="version_probe_"+uuid.uuid4().hex,
                     milvus_version_db=str(output/"probe_versions.sqlite3"),milvus_chunk_batch_size=1)
    created=False
    try:
        client=manager.get_client()
        ensure_auto_chunk_collection(client,isolated,1024); created=True
        probe=deepcopy(original); probe["chunks"]=probe["chunks"][:2]
        prepared=prepare_import_chunks(probe,isolated)
        with _sdk_operation("live_legacy_seed"):
            client.insert(isolated.milvus_chunk_collection,data=prepared["records"],timeout=settings.timeout)
        probe_registry=VersionRegistry(isolated); probe_registry.bootstrap(client)
        prior=visible_rows(client,probe_registry,probe["item_name"])
        broken=FailSecondInsert(client)
        try: node_import_milvus(probe,settings=isolated,output_dir=output,client=broken)
        except ValueError: pass
        else: raise AssertionError("Expected failure did not occur")
        if visible_rows(client,probe_registry,probe["item_name"])!=prior:
            raise AssertionError("Probe failed import changed visible rows")
        probe_success=node_import_milvus(probe,settings=isolated,output_dir=output,client=client)
        if probe_registry.cleanup(client)!=0: raise AssertionError("Early cleanup")
        # 只调整一次性测试作用域时间，不改变业务版本和配置保留时间。
        with probe_registry.transaction("IMMEDIATE") as db:
            db.execute("UPDATE versions SET changed=? WHERE scope=? AND status IN ('failed','retired')",
                       (time.time()-7200,probe_registry.scope))
        if probe_registry.cleanup(client)!=2: raise AssertionError("Expired failed/retired cleanup incomplete")
        if {r["pk"] for r in visible_rows(client,probe_registry,probe["item_name"])}!=set(probe_success["chunk_storage_record_ids"]):
            raise AssertionError("Cleanup changed active version")
        registry=VersionRegistry(settings); registry.bootstrap(client)
        before=visible_rows(client,registry,original["item_name"])
        if len(before)!=len(original["chunks"]): raise AssertionError("Existing real slice count unexpected")
        old_ids={r["pk"] for r in before}
        search_probes(manager,original,old_ids)
        # 重用原任务35片。强制32一批，让第2批失败，已写候选不可见。
        failing_settings=replace(settings,milvus_chunk_batch_size=32)
        broken=FailSecondInsert(client)
        try: node_import_milvus(original,settings=failing_settings,output_dir=output,client=broken)
        except ValueError: pass
        else: raise AssertionError("Real expected failure did not occur")
        after_failure=visible_rows(client,registry,original["item_name"])
        if {r["pk"] for r in after_failure}!=old_ids or broken.calls!=2:
            raise AssertionError("Old real version changed after partial insert")
        search_probes(manager,original,old_ids)
        success=node_import_milvus(original,settings=settings,output_dir=output,client=client)
        rows=visible_rows(client,registry,original["item_name"])
        new_ids=set(success["chunk_storage_record_ids"])
        if len(rows)!=len(original["chunks"]) or {r["pk"] for r in rows}!=new_ids or not new_ids.isdisjoint(old_ids):
            raise AssertionError("New version ID/count mismatch")
        expected={r["source_chunk_id"]:r for r in prepare_import_chunks({**original,**success},settings)["records"]}
        for row in rows:
            record=expected[row["source_chunk_id"]]
            for key,value in record.items():
                if key not in {"dense","sparse"} and row[key]!=value: raise AssertionError("Content metadata mismatch")
            if len(row["dense"])!=1024 or not all(math.isclose(a,b,rel_tol=1e-6,abs_tol=1e-7) for a,b in zip(row["dense"],record["dense"],strict=True)):
                raise AssertionError("Dense mismatch")
            sparse={int(k):v for k,v in row["sparse"].items()}
            if set(sparse)!=set(record["sparse"]) or not all(math.isclose(sparse[k],v,rel_tol=1e-6,abs_tol=1e-7) for k,v in record["sparse"].items()):
                raise AssertionError("Sparse mismatch")
        search_probes(manager,{**original,**success},new_ids)
        with _sdk_operation("live_old_physical_rows"):
            retained=client.query(settings.milvus_chunk_collection,filter="pk in "+json.dumps(sorted(old_ids)),
                output_fields=["count(*)"],consistency_level="Strong",timeout=settings.timeout)
        if retained[0]["count(*)"]!=len(old_ids): raise AssertionError("Old real data deleted too early")
        if backup.read_bytes()!=raw: raise AssertionError("Source backup modified")
        report={"status":"PASS","collection":settings.milvus_chunk_collection,"real_count":len(rows),
                "failed_batch":2,"failed_candidate_inserted":32,"old_version_searchable_after_failure":True,
                "old_physical_rows_preserved":len(old_ids),"new_version_only_searchable":True,
                "dense_sparse_metadata_verified":True,"hybrid_probes":9,"expired_probe_versions_cleaned":2,
                "source_unchanged":True,"model_calls":0,"active_version":success["milvus_import_version"],
                "version_db":str(registry.path),"candidate_backup":str(success["milvus_import_result_path"])}
    finally:
        try:
            if created:
                with _sdk_operation("drop_owned_version_probe"):
                    client.drop_collection(isolated.milvus_chunk_collection,timeout=settings.timeout)
        finally: manager.close()
    report["probe_collection_removed"]=True
    (output/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    logger.info("[run_live] 版本发布实测通过 | 生效切片=%d",report["real_count"])
    return report


def main():
    parser=argparse.ArgumentParser(); parser.add_argument("--backup",type=Path,required=True)
    args=parser.parse_args(); load_dotenv(ROOT/".env",override=False)
    (ROOT/"outputs").mkdir(exist_ok=True)
    output=Path(tempfile.mkdtemp(prefix="version_import_check_",dir=ROOT/"outputs"))
    configure_logging(output)
    try: run_live(args.backup,output)
    except Exception as error:
        print("FAIL:",type(error).__name__,"report directory:",output); return 1
    print("PASS:",output/"report.json"); return 0


if __name__=="__main__": raise SystemExit(main())

