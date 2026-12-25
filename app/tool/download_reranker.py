"""下载 BGE 重排序模型，并可验证纯本地问题/切片打分。"""

import argparse
from contextlib import contextmanager
from contextvars import copy_context
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
from threading import Event, Thread
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from workflow_logging import configure_logging, logger, log_step

MODEL_ID = "BAAI/bge-reranker-v2-m3"
FILES = (
    "model.safetensors", "config.json", "configuration.json", "tokenizer.json",
    "tokenizer_config.json", "special_tokens_map.json", "sentencepiece.bpe.model", "README.md",
)


@contextmanager
def download_stage(stage: str):
    """长时间下载、校验与加载每 15 秒报告一次，退出时回收提示线程。"""
    stopped, started = Event(), time.monotonic()

    def report():
        while not stopped.wait(15):
            logger.info("[download_reranker] 阶段=%s | 处理中 | 耗时=%.1fs",
                        stage, time.monotonic() - started)

    logger.info("[download_reranker] 阶段=%s | 开始", stage)
    worker = Thread(target=copy_context().run, args=(report,), daemon=True)
    worker.start()
    try:
        yield
    finally:
        stopped.set()
        worker.join()


@log_step
def verify_reranker_files(destination: Path, expected_sizes: dict[str, int],
                          expected_hashes: dict[str, str]) -> dict:
    """检查八个文件的大小、JSON 和官方 SHA-256，返回核对后的清单。"""
    if set(expected_sizes) != set(FILES) or set(expected_hashes) != set(FILES):
        raise ValueError("模型文件清单不完整")
    checksums = {}
    for index, name in enumerate(FILES, 1):
        path = destination / name
        if not path.is_file() or path.stat().st_size <= 0 or path.stat().st_size != expected_sizes[name]:
            raise ValueError("模型文件缺失或大小不符")
        if name.endswith(".json"):
            json.loads(path.read_text(encoding="utf-8"))
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected_hashes[name].lower():
            raise ValueError("模型文件哈希与官方清单不符")
        checksums[name] = {"bytes": path.stat().st_size, "sha256": digest}
        logger.info("[verify_reranker_files] 校验完成 | 文件=%s | 进度=%d/%d | 字节数=%d",
                    name, index, len(FILES), path.stat().st_size)
    return checksums


@log_step
def download_reranker(destination: Path) -> Path:
    """从 ModelScope 下载一套 safetensors 权重，校验后保存清单并返回目录。"""
    from modelscope_hub import HubApi
    from modelscope.hub.snapshot_download import snapshot_download

    destination = destination.expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with download_stage("获取模型文件清单"):
        rows = HubApi().list_repo_files(MODEL_ID, "model", revision="master")
    sizes = {row.path: row.size for row in rows if row.path in FILES}
    hashes = {row.path: row.sha256 for row in rows if row.path in FILES}
    if set(sizes) != set(FILES) or any(type(size) is not int or size <= 0 for size in sizes.values()):
        raise ValueError("上游模型文件清单不完整")
    if any(not isinstance(value, str) or len(value) != 64
           or any(char not in "0123456789abcdefABCDEF" for char in value) for value in hashes.values()):
        raise ValueError("上游模型文件哈希无效")
    logger.info("[download_reranker] 模型=%s | 文件数=%d | 总字节数=%d | 目录=%s",
                MODEL_ID, len(sizes), sum(sizes.values()), destination)
    with download_stage("下载或复用模型文件"):
        # SDK 可能把失败请求的完整 URL 写进异常日志；保留项目安全日志及进度提示。
        sdk_logger = logging.getLogger("modelscope_hub.download")
        previous_level = sdk_logger.level
        sdk_logger.setLevel(logging.CRITICAL + 1)
        try:
            snapshot_download(MODEL_ID, revision="master", local_dir=str(destination),
                              allow_patterns=list(FILES), max_workers=4)
        finally:
            sdk_logger.setLevel(previous_level)
    with download_stage("文件完整性校验"):
        checksums = verify_reranker_files(destination, sizes, hashes)
    manifest = {"model_id": MODEL_ID, "source": "modelscope", "requested_revision": "master",
                "upstream_sha256_verified": True, "files": checksums, "total_bytes": sum(sizes.values())}
    target = destination / "download_manifest.json"
    temporary = destination / "download_manifest.json.tmp"
    temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)
    logger.info("[download_reranker] 下载及校验完成 | 文件数=%d | 清单=%s", len(checksums), target)
    return destination


@log_step
def verify_reranker_inference(destination: Path) -> dict:
    """只加载本地权重，用两个固定中文片段验证打分和基本相关性顺序。"""
    with download_stage("本地模型加载与打分验证"):
        import torch
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        device = "cuda:0" if torch.cuda.is_available() else "cpu"
        dtype = torch.float16 if device.startswith("cuda") else torch.float32
        logger.info("[verify_reranker_inference] 设备=%s | 本地加载=True | 测试对数=2", device)
        tokenizer = AutoTokenizer.from_pretrained(str(destination), local_files_only=True, trust_remote_code=False)
        model = AutoModelForSequenceClassification.from_pretrained(
            str(destination), local_files_only=True, trust_remote_code=False,
            use_safetensors=True, torch_dtype=dtype,
        ).to(device).eval()
        pairs = [
            ["万用表如何测量直流电压？", "黑表笔插入COM孔，红表笔插入电压孔，选择直流电压档，将表笔并联到被测电路，读取电压。"],
            ["万用表如何测量直流电压？", "番茄鸡蛋面需要先炒鸡蛋和番茄，加水煮开，放入面条煮熟。"],
        ]
        inputs = tokenizer(pairs, padding=True, truncation=True, max_length=256, return_tensors="pt").to(device)
        with torch.inference_mode():
            scores = model(**inputs).logits.reshape(-1).float().cpu()
        if scores.numel() != 2 or not torch.isfinite(scores).all().item() or not (scores[0] > scores[1]).item():
            raise ValueError("模型本地打分验证失败")
    report = {"status": "passed", "model_id": MODEL_ID, "model_path": str(destination),
              "device": device, "pairs": 2, "finite_scores": True, "relevant_ranked_first": True,
              "local_files_only": True}
    logger.info("[verify_reranker_inference] PASS | 得分有效 | 相关片段排名靠前 | 测试对数=2")
    return report


@log_step
def main() -> int:
    """从参数或 .env 读取目标目录，下载并按需进行本地打分验证。"""
    load_dotenv(ROOT / ".env", override=False)
    parser = argparse.ArgumentParser(description="下载 BAAI/bge-reranker-v2-m3 重排序模型")
    parser.add_argument("--model-dir", type=Path,
                        default=Path(os.getenv("RERANKER_MODEL_PATH") or "models/bge-reranker-v2-m3"))
    parser.add_argument("--smoke-test", action="store_true", help="下载后使用本地模型验证两条中文片段打分")
    args = parser.parse_args()
    target = args.model_dir.expanduser()
    target = target if target.is_absolute() else ROOT / target
    path = download_reranker(target)
    if args.smoke_test:
        report = verify_reranker_inference(path)
        report_path = ROOT / "outputs/reranker-download/inference_check.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.info("[download_reranker] 打分验证报告=%s", report_path)
    print(f"重排序模型已就绪：{path}")
    return 0


if __name__ == "__main__":
    configure_logging(ROOT / "outputs/reranker-download")
    try:
        raise SystemExit(main())
    except Exception:
        print("模型准备失败，异常类型与位置见日志；可重新运行复用已下载文件。")
        raise SystemExit(1) from None
