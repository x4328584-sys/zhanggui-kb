"""重建后只读核对已发布资料，可额外对一页合成文档运行真实解析。"""
import argparse
import hashlib
import logging
import tempfile
import time
from pathlib import Path

from catalog import ROOT, PRIVATE, read, require
from dotenv import dotenv_values


def sample_pdf():
    stream = (b"BT /F1 24 Tf 60 730 Td (Zhanggui document verification) Tj "
              b"0 -65 Td /F1 16 Tf (The catalog contains product manuals.) Tj "
              b"0 -35 Td (Verification number 734629.) Tj ET\n")
    entries = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n"%len(stream)+stream+b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    result = b"%PDF-1.4\n"
    xref = b"xref\n0 6\n0000000000 65535 f \n"
    for i, obj in enumerate(entries,1):
        xref += b"%010d 00000 n \n"%len(result)
        result += b"%d 0 obj\n"%i+obj+b"\nendobj\n"
    return result+xref+b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"%len(result)


def check_pdf(env):
    from mineru_api import parse_remote_pdf
    with tempfile.TemporaryDirectory(dir=PRIVATE) as tmp:
        path=Path(tmp)/"verification.pdf"
        path.write_bytes(sample_pdf())
        doc=parse_remote_pdf(path,tmp,api_url=env["MINERU_API_URL"],
                             api_key=env["MINERU_API_KEY"],timeout_seconds=360)
        require("734629" in doc.read_text(encoding="utf-8-sig").replace(" ",""),"PDF check missing")
    print("[OK] MinerU upload, parse, download, text",flush=True)


def check_assets(env, manifest):
    import httpx
    from minio import Minio
    from utils.image_url_utils import load_image_link_config,refresh_minio_image_urls
    config=load_image_link_config(env)
    store=Minio("127.0.0.1:19000",access_key=config.access_key,secret_key=config.secret_key,
                secure=False,region=config.region)
    images=manifest["images"]
    require(isinstance(images, dict), "invalid images")
    keys={item.object_name for item in store.list_objects(config.bucket,prefix="zhanggui-images/",recursive=True)}
    require(keys.issuperset(images),"unavailable objects")
    if not images:
        print("[INFO] MinIO inventory checked; skip signed sample and anonymous check: no images in manifest",
              flush=True)
        return
    chosen=sorted(images)[::max(1,len(images)//4)][:4]
    links=refresh_minio_image_urls([config.public_base+"/"+key for key in chosen],config=config)
    with httpx.Client(trust_env=False,timeout=30) as web:
        for key,url in zip(chosen,links,strict=True):
            require(url.startswith("http://127.0.0.1:19000/"),"unexpected link")
            response=web.get(url)
            response.raise_for_status()
            require(hashlib.sha256(response.content).hexdigest()==images[key]["sha256"],"invalid object")
        require(web.get(config.public_base+"/"+chosen[0]).status_code in (401,403),"anonymous object")
    print("[OK] MinIO inventory and signed samples",len(images),len(chosen),flush=True)


def check_index(env, manifest):
    from kb.import_process.item_services import load_item_config
    from kb.milvus_versions import VersionRegistry
    from pymilvus import MilvusClient
    settings=load_item_config(env)
    registry=VersionRegistry(settings)
    db=MilvusClient(uri=settings.milvus_uri,token=settings.milvus_token,db_name=settings.milvus_database,timeout=30)
    try:
        with registry.search_filter() as expr:
            count=db.query(settings.milvus_chunk_collection, filter=expr,output_fields=["count(*)"],
                          timeout=40,consistency_level="Strong")[0]["count(*)"]
        items=db.query(settings.milvus_collection,filter="",output_fields=["count(*)"],
                       timeout=40,consistency_level="Strong")[0]["count(*)"]
        print("[INFO] Milvus items and active chunks",items,count,flush=True)
        require((items,count)==(manifest["counts"].get("documents",manifest["counts"]["versions"]),manifest["counts"]["chunks"]),"counts")
    finally:
        db.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--pdf",action="store_true")
    parser.add_argument("--manifest",type=Path)
    args=parser.parse_args()
    env=dotenv_values(ROOT/".env",interpolate=False)
    require(env["MILVUS_URI"]=="http://127.0.0.1:19531" and env["MINIO_ENDPOINT"]=="http://127.0.0.1:19000"
            and env["MINERU_API_URL"]=="http://127.0.0.1:18000","new endpoints only")
    manifest_path = (args.manifest or PRIVATE/"verified.json").resolve(strict=True)
    require(manifest_path.is_relative_to(PRIVATE.resolve()),"manifest outside private recovery dir")
    print(f"[INFO] 验收清单：{manifest_path.name}",flush=True)
    manifest=read(manifest_path)
    check_index(env,manifest)
    check_assets(env,manifest)
    if args.pdf:
        check_pdf(env)


if __name__=="__main__":
    import traceback
    logging.disable(logging.CRITICAL)
    start=time.monotonic()
    try:
        main()
    except Exception as err:
        print("[ERROR]",type(err).__name__,[(Path(f.filename).name,f.lineno)
              for f in traceback.extract_tb(err.__traceback__)],flush=True)
        raise SystemExit(1)
    finally:
        print("[INFO] elapsed",round(time.monotonic()-start,1),"s")
