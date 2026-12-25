"""Milvus 真实 REST+SDK 连接验证，可选临时集合 Dense/Sparse 写入检索。"""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
import uuid

from dotenv import load_dotenv
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kb.import_process.item_services import load_item_config, upsert_item_record
from workflow_logging import configure_logging, logger, log_step


@log_step
def check_connection(settings, write_test=False):
    """检查鉴权和SDK；可选唯一临时集合内验证双向量、幂等写入及清理。"""
    from pymilvus import MilvusClient

    if not settings.milvus_uri or not settings.milvus_token:
        raise ValueError("MILVUS_URI and MILVUS_TOKEN are required")
    if write_test and (settings.embedding_backend != "bge_m3" or settings.embedding_dimension != 1024):
        raise ValueError("Write probe requires the configured BGE-M3 1024-dimensional backend")
    with requests.Session() as session:
        session.trust_env = False
        endpoint = settings.milvus_uri.rstrip("/") + "/v2/vectordb/collections/list"
        response = session.post(endpoint, headers={"Authorization": "Bearer " + settings.milvus_token},
                                json={"dbName": settings.milvus_database}, timeout=(5, 15), allow_redirects=False)
        response.raise_for_status()
        if response.json().get("code") != 0:
            raise RuntimeError("Authenticated REST check failed")
        anonymous = session.post(endpoint, json={"dbName": settings.milvus_database}, timeout=(5, 15), allow_redirects=False)
        if anonymous.status_code not in (401, 403) and anonymous.json().get("code") not in (401, 403, 1800):
            raise RuntimeError("Anonymous requests were not explicitly rejected")
        client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token, db_name=settings.milvus_database, timeout=30)
        report = {"status": "PASS", "rest_authenticated": True, "anonymous_rejected": True,
                  "write_test": write_test}
        try:
            report["server_version"] = client.get_server_version()
            client.list_collections()
            if write_test:
                name = "zhanggui_deploy_probe_" + uuid.uuid4().hex
                temporary = replace(settings, milvus_collection=name)
                if client.has_collection(name):
                    raise RuntimeError("Unexpected existing probe collection; nothing modified")
                try:
                    record = {"id": "probe", "item_id": "probe", "item_name": "deployment probe", "file_title": "probe",
                              "source_path": "deployment-probe", "search_text": "deployment probe", "metadata": {},
                              "dense": [1.0] + [0.0] * 1023, "sparse": {7: 1.0, 11: 0.5}}
                    upsert_item_record(record, temporary, session)
                    upsert_item_record(record, temporary, session)
                    client.flush(name)
                    client.load_collection(name)
                    rows = client.query(name, filter='id == "probe"', output_fields=["id"], consistency_level="Strong")
                    if len(rows) != 1 or rows[0]["id"] != "probe":
                        raise RuntimeError("Idempotent write check failed")
                    for field in ("dense", "sparse"):
                        hits = client.search(name, data=[record[field]], anns_field=field, limit=1,
                                             search_params={"metric_type": "IP"}, consistency_level="Strong")
                        if not hits or not hits[0] or hits[0][0]["id"] != "probe":
                            raise RuntimeError("Vector search check failed")
                    report.update(dense_dimension=1024, sparse_search=True, repeated_upsert_count=1)
                finally:
                    if client.has_collection(name):
                        client.drop_collection(name)
                        logger.info("[check_connection] 本次专用临时集合已清理")
        finally:
            client.close()
    return report


def main():
    """读取本地配置，默认只读连通性检查，显式 --write-test 才写入临时集合。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-test", action="store_true")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env", override=False)
    configure_logging(ROOT / "outputs/deployment")
    try:
        report = check_connection(load_item_config(), args.write_test)
    except Exception as error:
        print("FAIL:", type(error).__name__, "详见本次日志；未生成成功报告")
        return 1
    path = ROOT / "outputs/deployment" / ("milvus_live_" + uuid.uuid4().hex + ".json")
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
