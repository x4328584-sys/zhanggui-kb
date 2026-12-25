"""只读核对掌柜已有服务。只有显式 --apply 且应用层验证通过后才更新本地地址。"""
import argparse
import io
import ipaddress
import logging
import os
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor

from dotenv import dotenv_values
import httpx
from pymongo import MongoClient


ROOT = Path(__file__).resolve().parents[2]
KEYS = ("MONGODB_URI", "MILVUS_URI", "MINIO_ENDPOINT", "MINIO_PUBLIC_BASE_URL", "MINERU_API_URL")


def addresses(data, current):
    config = dotenv_values(stream=io.StringIO(data.decode("utf-8-sig")), interpolate=False)
    old = urlsplit(config["MONGODB_URI"]).hostname
    ipaddress.IPv4Address(old)
    proposed = str(ipaddress.IPv4Address(current or old))
    if ipaddress.IPv4Address(old).is_loopback and proposed != old:
        raise ValueError("本机代理模式禁止改发到公网。请核对实例并更新加密通道配置。")
    lines = data.splitlines(keepends=True)
    keys = set()
    for i, line in enumerate(lines):
        key = line.partition(b"=")[0].decode("utf-8-sig").strip()
        if key not in KEYS:
            continue
        value = config[key]
        endpoint = urlsplit(value if "://" in value else "//" + value)
        if endpoint.hostname != old or line.count(old.encode()) != 1 or key in keys:
            raise ValueError("服务地址不一致，请逐项核对")
        keys.add(key)
        lines[i] = line.replace(old.encode(), proposed.encode())
    if keys != set(KEYS):
        raise ValueError("服务配置缺失")
    updated = b"".join(lines)
    result = dotenv_values(stream=io.StringIO(updated.decode("utf-8-sig")), interpolate=False)
    if any(result[k] != v for k,v in config.items() if k not in KEYS):
        raise ValueError("检测到非地址字段变化")
    return updated, result


def check(env, service):
    try:
        if service == "MongoDB":
            with MongoClient(env["MONGODB_URI"], serverSelectionTimeoutMS=4600, connectTimeoutMS=4000,
                             socketTimeoutMS=4200) as client:
                db = client[env["MONGODB_DATABASE"]]
                db.command("ping")
                if env["MONGODB_COLLECTION"] not in db.list_collection_names():
                    raise ValueError("未找到原来的历史集合")
        elif service == "Milvus":
            from pymilvus import MilvusClient
            c = MilvusClient(uri=env["MILVUS_URI"], token=env["MILVUS_TOKEN"],
                             db_name=env["MILVUS_DATABASE"], timeout=6)
            try:
                if not c.list_collections(timeout=5):
                    raise ValueError("知识库为空")
            finally:
                c.close()
        else:
            with httpx.Client(trust_env=False, timeout=6) as client:
                if service == "MinIO":
                    host = env["MINIO_ENDPOINT"]
                    if "://" not in host:
                        host = "http://" + host
                    client.get(host.rstrip("/")+"/minio/health/ready").raise_for_status()
                else:
                    resp = client.get(env["MINERU_API_URL"].rstrip("/")+"/openapi.json")
                    resp.raise_for_status()
                    if "paths" not in resp.json():
                        raise ValueError("接口返回无效")
        return service, "OK"
    except Exception as exc:
        return service, type(exc).__name__


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", help="从云服务器详情页核对的主 IPv4 公网 IP")
    parser.add_argument("--apply", action="store_true", help="四项通过后原子更新本机 .env")
    parser.add_argument("--query-only", action="store_true", help="查询模式只要求 MongoDB 和 Milvus")
    args = parser.parse_args()
    if args.apply and args.query_only:
        parser.error("更新五个服务地址需通过全部检查")
    logging.disable(logging.CRITICAL)
    path = ROOT/".env"
    original = path.read_bytes()
    try:
        updated, env = addresses(original, args.host)
    except ValueError:
        parser.error("服务地址不一致或试图绕过本机代理。使用加密通道时请省略 --host 和 --apply。")
    services = ["MongoDB", "Milvus"] if args.query_only else ["MongoDB", "Milvus", "MinIO", "MinerU"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(pool.map(lambda service:check(env,service), services))
    for name, status in results.items():
        print(name, status)
    if any(status != "OK" for status in results.values()):
        print("未通过，保持原本地配置。")
        return 1
    if args.apply and original != updated:
        if path.read_bytes() != original:
            raise RuntimeError("配置已被他处修改")
        with tempfile.NamedTemporaryFile(dir=ROOT, prefix=".env.", delete=False) as f:
            f.write(updated)
        try:
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)
        print("已更新五个服务地址，请重启掌柜。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
