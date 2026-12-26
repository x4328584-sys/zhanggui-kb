"""默认仅离线验收。--restore 要求新机加密回执和已经建立的本机转发。"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import tempfile
import time

from catalog import IMAGE_REF, ROOT, PRIVATE, audit, document_states, load_state, read, require, snapshot
from client import folder, unpack
from dotenv import dotenv_values
from settings import client_config


def rewrite(state, images, base):
    # 备份中的历史签名只用于识别对象键，不访问原 HTTP 地址。
    used = set()
    def replace(match):
        key = match[1]
        require(key in images,"引用了没有原件的图片")
        used.add(key)
        return base.rstrip("/") + "/" + key
    for chunk in state["chunks"]:
        text = IMAGE_REF.sub(replace,chunk["content"])
        require("/zhanggui-images/zhanggui-images/" not in IMAGE_REF.sub("",text),
                "仍有未处理的图片地址")
        chunk["content"] = text
        chunk.pop("pk", None)
        chunk.pop("import_version",None)
    return used


def item_record(state):
    aliases=state.get("item_aliases") or []
    name=state["item_name"]
    record={"id":state["item_document_id"],"item_id":state["item_id"],"item_name":name,
            "file_title":state["file_title"],"source_path":str(state.get("source_path") or ""),
            "search_text":"\n".join([name,*aliases]),"dense":state["item_dense_vector"],
            "sparse":state["item_sparse_vector"],
            "metadata":{"aliases":aliases,"chunk_ids":[c["chunk_id"] for c in state["chunks"]],
            "recognition_source":state.get("item_recognition_source",""),"task_id":state["task_id"]}}
    require(len(json.dumps(record["metadata"],ensure_ascii=False,allow_nan=False).encode())<=60000,
            "商品元数据超过容量")
    json.dumps(record,allow_nan=False)
    return record


def checked_states(env, manifest, config):
    for (version, name, path), meta in zip(snapshot(env),manifest["documents"],strict=True):
        require(isinstance(meta, dict), "无效的备份核对条目")
        state=load_state(version, name, path, expected=meta)
        used=rewrite(state,manifest["images"],config["MINIO_PUBLIC_BASE_URL"])
        yield state, [item_record(doc) for doc in document_states(state)], used


def preflight(env, manifest, config):
    images = manifest["images"]
    require(isinstance(images, dict), "图片清单无效")
    found, documents = set(), set()
    for i,(state, records, used) in enumerate(checked_states(env,manifest,config),1):
        found.update(used)
        for record in records:
            require(record["id"] not in documents,"文档主键重复")
            documents.add(record["id"])
        if i%10==0:
            print(f"[INFO] 商品与图片引用 {i}/{len(manifest['documents'])}",flush=True)
    require(found == images.keys(), "恢复清单包含正文未引用的图片")
    require(all(Path(key).stem == images[key]["sha256"] for key in found), "图片对象键与哈希不符")
    print("[INFO] 可重建的商品主体和正文引用图片",len(documents),len(found),flush=True)
    return documents


def upload(store, bucket, images):
    existing = {o.object_name:o for o in store.list_objects(bucket,prefix="zhanggui-images/",recursive=True)}
    require(not set(existing).difference(images),"目标桶存在其他业务数据")
    def put(key):
        entry=images[key]
        path=(ROOT/entry["file"]).resolve(strict=True)
        require(path.is_relative_to(ROOT/"outputs"),"文件超出受信目录")
        data=path.read_bytes()
        require(hashlib.sha256(data).hexdigest()==entry["sha256"],"图片在校验后发生变化")
        etag=hashlib.md5(data,usedforsecurity=False).hexdigest()
        if key in existing:
            require(existing[key].etag==etag,"拒绝覆盖不同内容的同名对象")
        else:
            result=store.put_object(bucket,key,io.BytesIO(data),len(data),content_type="image/jpeg")
            require(result.etag==etag,"上传回执不匹配")
    with ThreadPoolExecutor(max_workers=6) as pool:
        for i,_ in enumerate(pool.map(put,images),1):
            if i%250==0 or i==len(images):
                print(f"[INFO] 对象 {i}/{len(images)}",flush=True)


def publish_manuals(state, settings, client, output_dir):
    """每份手册独立预检，所有记录绑定一个候选版本并一次性发布。"""
    from app.tool.manual_batch_publish import _verify_records
    from kb.import_process.milvus_auto_import import (
        ensure_auto_chunk_collection, insert_auto_chunks, prepare_import_chunks)
    from kb.import_process.node_import_milvus import save_import_backup
    from kb.milvus_versions import VersionRegistry

    parts = [prepare_import_chunks(doc, settings) for doc in document_states(state)]
    merged = {key: [v for part in parts for v in part[key]] for key in ("chunks", "records")}
    merged["item_name"] = state["item_name"]
    ensure_auto_chunk_collection(client, settings, parts[0]["dimension"])
    registry = VersionRegistry(settings)
    registry.bootstrap(client)
    version = registry.begin(state["item_name"])
    try:
        merged["import_version"] = version
        for chunk, row in zip(merged["chunks"], merged["records"], strict=True):
            chunk["import_version"] = row["metadata"]["import_version"] = version
        chunks = insert_auto_chunks(client, merged, settings)
        _verify_records(client, settings, merged, chunks)
        target = save_import_backup(state, {"chunks":chunks, "milvus_import_version":version}, output_dir)
        registry.publish(version, target)
        return version
    except Exception:
        registry.fail(version)
        raise


def publish(old, manifest, config, directory, documents):
    import httpx
    from minio import Minio
    from pymilvus import MilvusClient
    from pymongo import MongoClient
    import requests
    from kb.import_process.item_services import load_item_config, upsert_item_record
    from kb.import_process.node_import_milvus import node_import_milvus
    from app.tool.manual_batch_publish import _read_records
    from kb.milvus_versions import version_filter
    from kb.milvus_versions import VersionRegistry
    # 先复查所有商品，再允许任何目标集合、对象或恢复标记写入。
    require(preflight(old, manifest, config) == documents, "预检文档集合变化")
    settings=load_item_config({**old,**config})
    cert=(directory/"server.crt").read_bytes()
    _,expected=unpack(directory,(directory/"receipt.txt").read_text())
    require(expected==cert,"回执不匹配")
    with httpx.Client(trust_env=False,timeout=12) as web:
        web.get(config["MINERU_API_URL"]+"/v1/health",headers={
            "Authorization":"Bearer "+config["MINERU_API_KEY"]}).raise_for_status()
    with MongoClient(config["MONGODB_URI"],serverSelectionTimeoutMS=7000,timeoutMS=12000) as mongo:
        db=mongo[config["MONGODB_DATABASE"]]
        db.command("ping")
        if config["MONGODB_COLLECTION"] not in db.list_collection_names():
            db.create_collection(config["MONGODB_COLLECTION"])
    store=Minio("127.0.0.1:19000",access_key=config["MINIO_ACCESS_KEY"],
                secret_key=config["MINIO_SECRET_KEY"],secure=False,region="us-east-1")
    client=MilvusClient(uri=settings.milvus_uri,token=settings.milvus_token,db_name=settings.milvus_database,
                        timeout=30)
    try:
        marker=directory/"restore.sha256"
        checksum=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()+cert).hexdigest()
        collections=set(client.list_collections(timeout=15))
        if not marker.exists():
            require(not collections and not Path(settings.milvus_version_db).exists(),"目标知识库非空")
            with marker.open("x") as file:
                file.write(checksum)
        require(marker.read_text()==checksum and collections.issubset({
                settings.milvus_collection,settings.milvus_chunk_collection}),"恢复目标或清单有变化")
        upload(store,config["MINIO_BUCKET"],manifest["images"])
        registry=VersionRegistry(settings)
        with registry.transaction() as db:
            active=dict(db.execute("SELECT item, version FROM active WHERE scope=?",(registry.scope,)))
        with requests.Session() as session:
            session.trust_env=False
            for i,(state,records,_) in enumerate(checked_states(old,manifest,config),1):
                name=state["item_name"]
                version=active.get(name)
                if not version:
                    for record in records:
                        upsert_item_record(record, settings, session)
                    output = ROOT/"outputs"/"rebuilt"/directory.name
                    if len(records) > 1:
                        version = publish_manuals(state, settings, client, output)
                    else:
                        result = node_import_milvus(state, settings=settings, client=client, output_dir=output)
                        version = result["milvus_import_version"]
                rows = _read_records(client, settings, version_filter(name, version))
                expected_keys = Counter((c["source_chunk_id"], c["task_id"], c["item_document_id"])
                                        for c in state["chunks"])
                require(Counter((r["source_chunk_id"], r["task_id"], r["document_id"])
                                for r in rows) == expected_keys, "切片回读不一致")
                print(f"[INFO] 已发布并回读 {i}/{len(manifest['documents'])}",flush=True)
        client.load_collection(settings.milvus_collection,timeout=45)
        items=client.query(settings.milvus_collection,filter="",output_fields=["id"],
                limit=len(documents)+1,consistency_level="Strong",timeout=45)
        require({r["id"] for r in items}==documents,"主体回读不一致")
    finally:
        client.close()


def activate(original, config, directory):
    source=ROOT/".env"
    require(source.read_bytes()==original,"本地配置已被其他操作修改")
    backup=directory/"before.env"
    if not backup.exists():
        with backup.open("xb") as file:
            file.write(original)
    require(backup.read_bytes()==original,"原配置与备份不同")
    with tempfile.NamedTemporaryFile(dir=directory,delete=False) as stream:
        stream.write(original)
        temp=Path(stream.name)
    try:
        previous=dotenv_values(source,interpolate=False)
        entries=original.splitlines(keepends=True)
        newline=b"\r\n" if b"\r\n" in original else b"\n"
        pending=dict(config)
        for n,line in enumerate(entries):
            key=line.partition(b"=")[0].decode("utf-8-sig").strip()
            if key in config:
                require(key in pending,"目标键重复")
                value=pending.pop(key)
                end=line[len(line.rstrip(b"\r\n")):]
                entries[n]=line.partition(b"=")[0]+b"="+value.encode()+end
        if pending and entries and not entries[-1].endswith(b"\n"):
            entries.append(newline)
        entries.extend((k+"="+v).encode()+newline for k,v in pending.items())
        temp.write_bytes(b"".join(entries))
        require(dict(dotenv_values(temp,interpolate=False))=={**previous,**config},"配置校验失败")
        require(source.read_bytes()==original,"切换前检测到并发修改")
        os.replace(temp,source)
    finally:
        temp.unlink(missing_ok=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--restore",metavar="NEW_INSTANCE")
    p.add_argument("--activate",action="store_true")
    args=p.parse_args()
    if args.activate and not args.restore:
        p.error("--activate requires --restore")
    original=(ROOT/".env").read_bytes()
    old=dotenv_values(ROOT/".env",interpolate=False)
    if args.restore:
        directory=folder(args.restore)
        seed,_=unpack(directory,(directory/"receipt.txt").read_text())
    else:
        directory=PRIVATE/"offline"
        seed=bytes(32)
    config=client_config(seed,old,directory/"rebuilt.sqlite3")
    require(old["MILVUS_URI"]!=config["MILVUS_URI"],"已完成切换，禁止重放")
    manifest=audit()
    documents=preflight(old,manifest,config)
    if args.restore:
        publish(old,manifest,config,directory,documents)
        print("[INFO] 远端回读通过",flush=True)
        if args.activate:
            activate(original,config,directory)
            print("[INFO] 已切换配置，请重新启动应用",flush=True)
    else:
        print("[INFO] 仅离线检查，本地配置未修改，未连接远端",flush=True)


if __name__=="__main__":
    import traceback
    logging.disable(logging.CRITICAL)
    start=time.monotonic()
    try:
        main()
    except Exception as err:
        print("[ERROR]",type(err).__name__,[(Path(f.filename).name,f.lineno)
            for f in traceback.extract_tb(err.__traceback__)])
        raise SystemExit(1)
    finally:
        print("[INFO] 用时",round(time.monotonic()-start,1),"s")
