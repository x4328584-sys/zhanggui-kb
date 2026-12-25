"""重建专用密钥从新机随机种子分别派生，旧 .env 不参与生成。"""
import hmac


def values(seed):
    if len(seed) != 32:
        raise ValueError("seed")
    return {key: hmac.digest(seed, key.encode("ascii"), "sha256").hex()[:48]
            for key in ("mongo", "milvus", "minio", "mineru")}


def client_config(seed, previous, version_path):
    secrets = values(seed)
    legacy = list(dict.fromkeys(v for v in
           [previous["MINIO_PUBLIC_BASE_URL"], previous["MINIO_ENDPOINT"].rstrip("/") + "/" +
            previous["MINIO_BUCKET"], *previous.get("MINIO_LEGACY_PUBLIC_BASE_URLS","").split(",")] if v))
    return {
        "MINERU_API_URL":"http://127.0.0.1:18000", "MINERU_API_KEY":secrets["mineru"],
        "MINIO_ENDPOINT":"http://127.0.0.1:19000", "MINIO_ACCESS_KEY":"zhanggui-app",
        "MINIO_SECRET_KEY":secrets["minio"], "MINIO_BUCKET":"zhanggui-images",
        "MINIO_PUBLIC_BASE_URL":"http://127.0.0.1:19000/zhanggui-images",
        "MINIO_LEGACY_PUBLIC_BASE_URLS":",".join(legacy),
        "MONGODB_URI":"mongodb://zhanggui_app:" + secrets["mongo"] +
            "@127.0.0.1:27018/zhanggui?authSource=zhanggui&directConnection=true&retryWrites=false",
        "MONGODB_DATABASE":"zhanggui", "MONGODB_COLLECTION":"kb002",
        "MILVUS_URI":"http://127.0.0.1:19531", "MILVUS_TOKEN":"root:" + secrets["milvus"],
        "MILVUS_DATABASE":"default", "MILVUS_VERSION_DB":str(version_path).replace("\\","/"),
    }
