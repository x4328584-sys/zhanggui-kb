"""从 ModelScope 下载 BGE-M3 推理文件；不下载重复 ONNX 权重。"""

import argparse
import hashlib
import json
from pathlib import Path

from dotenv import load_dotenv

from workflow_logging import configure_logging, logger, log_step


@log_step
def download_bge(destination: Path) -> Path:
    """下载必要权重并生成哈希清单，返回绝对模型目录。"""
    from modelscope.hub.snapshot_download import snapshot_download

    destination = destination.expanduser().resolve()
    files = ["pytorch_model.bin", "colbert_linear.pt", "sparse_linear.pt", "config.json",
             "sentencepiece.bpe.model", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json",
             "config_sentence_transformers.json", "sentence_bert_config.json", "modules.json", "1_Pooling/config.json",
             "configuration.json", "README.md"]
    logger.info("[download_bge] 下载 BAAI/bge-m3 | 目录=%s", destination)
    snapshot_download("BAAI/bge-m3", local_dir=str(destination), allow_patterns=files, max_workers=4)
    checksums = {}
    for name in files:
        path = destination / name
        if not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"模型文件缺失或为空：{name}")
        with path.open("rb") as stream:
            checksums[name] = {"bytes": path.stat().st_size, "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    manifest = {"model_id": "BAAI/bge-m3", "source": "modelscope", "files": checksums}
    (destination / "download_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    logger.info("[download_bge] 下载及校验完成 | 文件数=%d", len(checksums))
    return destination


def main() -> int:
    """读取下载目录参数，初始化日志后下载；模型目录与应用 .env 分开管理。"""
    import os
    root = Path(__file__).resolve().parent
    load_dotenv(root / ".env", override=False)
    parser = argparse.ArgumentParser(description="下载 BGE-M3 推理权重")
    parser.add_argument("--model-dir", type=Path, default=Path(os.getenv("BGE_M3_MODEL_PATH") or root / "models/bge-m3"))
    args = parser.parse_args()
    configure_logging(root / "outputs/model-download")
    path = download_bge(args.model_dir)
    print(f"模型已下载至：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
