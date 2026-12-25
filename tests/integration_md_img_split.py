"""图片与切分节点真实集成测试；需显式 --live，调用已配置模型与 MinIO。"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import traceback
from unittest import TestCase

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from nodes import read_markdown_text
from workflow_logging import configure_logging, logger, log_step


@log_step
def prepare_test_input(source: Path, output_dir: Path, max_image_bytes: int) -> tuple[Path, set[str], int]:
    """检查真实本地图片，在独立目录复制测试输入；不修改原文及已有 new.md。"""
    from image_processing import read_image_asset, scan_markdown_images

    source = source.expanduser().resolve(strict=True)
    if source.name == "new.md":
        raise ValueError("测试应使用含本地图片的原始 Markdown，不接受已处理的 new.md")
    markdown = read_markdown_text(source)
    references, warnings = scan_markdown_images(markdown, source.parent)
    if warnings:
        raise ValueError("测试 Markdown 存在缺失的本地图片，请先补齐")
    if not references:
        raise ValueError("测试 Markdown 必须至少引用一张有效本地图片，不能以无图片跳过作为通过")
    assets = {reference["path"]: read_image_asset(reference["path"], max_image_bytes) for reference in references}
    output_dir.mkdir(parents=True, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="md_img_split_", dir=output_dir))
    input_dir = run_dir / "input"
    input_dir.mkdir()
    staged = input_dir / source.name
    shutil.copy2(source, staged)
    for path in assets:
        target = input_dir / path.relative_to(source.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    hashes = {asset["sha256"] for asset in assets.values()}
    logger.info("[prepare_test_input] 输入就绪 | 引用=%d | 独立图片=%d | 测试目录=%s", len(references), len(hashes), run_dir)
    return staged, hashes, len(references)


@log_step
def run_integration(source: Path, output_dir: Path, image_config, split_config) -> Path:
    """运行真实 LangGraph 并检查两个节点的衔接、结果和远程图片可读性。"""
    import requests
    from markdown_it import MarkdownIt
    from kb.import_process.node_md_img import node_md_img
    from image_processing import process_images
    from workflow import build_workflow

    check = TestCase()
    check.assertTrue(node_md_img is process_images, "node_md_img 必须与现有图片节点使用同一实现")
    source = source.expanduser().resolve(strict=True)
    original = source.read_bytes()
    staged, expected_hashes, reference_count = prepare_test_input(source, output_dir, image_config.max_image_bytes)
    run_dir = staged.parent.parent
    graph = build_workflow(run_dir, image_config=image_config, split_config=split_config)
    initial = {"source_path": staged, "file_title": source.stem}
    before = dict(initial)
    merged = dict(initial)
    order = []
    image_update = None
    for event in graph.stream(initial, stream_mode="updates"):
        for name, update in event.items():
            order.append(name)
            merged.update(update)
            if name == "process_images":
                image_update = update
    check.assertTrue(order == ["dispatch_task", "read_markdown", "process_images", "node_document_split"], "节点执行顺序不符")
    check.assertTrue(initial == before, "初始状态被原地修改")
    check.assertTrue(source.read_bytes() == original and staged.read_bytes() == original, "原始文档发生变化")
    check.assertTrue(image_update is not None, "图片节点未执行")
    results = merged["image_results"]
    check.assertTrue(len(results) == len(expected_hashes) and {item["sha256"] for item in results} == expected_hashes,
                     "图片去重数量或内容哈希不符合输入")
    check.assertTrue(not merged.get("image_warnings"), "图片节点有异常提示，请检查 image_warnings")
    updated = image_update["markdown"]
    check.assertTrue(merged["markdown"] == updated, "切分阶段改写了图片处理后的正文")
    check.assertTrue(merged["markdown_path"].name == "new.md", "没有生成 new.md")
    check.assertTrue(merged["markdown_path"].read_bytes().decode("utf-8") == updated, "new.md 与状态不一致")
    check.assertTrue((merged["image_manifest_path"].parent / "original.md").read_bytes() == original.decode("utf-8-sig").encode("utf-8"),
                     "图片节点原文备份不一致")
    parser = MarkdownIt("commonmark").enable("table")
    image_tokens = [child for token in parser.parse(updated) for child in (token.children or []) if child.type == "image"]
    converted = [token for token in image_tokens if token.attrGet("src") in {item["url"] for item in results}]
    check.assertTrue(len(converted) == reference_count, "本地图片引用没有全部替换")
    for item in results:
        matching = [token for token in converted if token.attrGet("src") == item["url"]]
        check.assertTrue(bool(item["summary"].strip()), "模型未生成摘要")
        check.assertTrue(all(item["summary"] in parser.renderer.renderInlineAsText(token.children or [], parser.options, {})
                             for token in matching), "图片摘要没有完整写入 Alt")
    chunks = merged["chunks"]
    check.assertTrue(bool(chunks) and "".join(chunk["content"] for chunk in chunks) == updated, "切片未完整还原图片处理后的正文")
    for chunk in chunks:
        check.assertTrue(chunk["content"] == updated[chunk["start_char"]:chunk["end_char"]], "切片原文位置错误")
        check.assertTrue(chunk["file_title"] == source.stem and chunk["source_path"] == str(staged), "切片上下文字段错误")
    for item in results:
        check.assertTrue(any(item["url"] in chunk["content"] for chunk in chunks), "图片链接被切断或丢失")
    stored = json.loads(merged["chunk_json_path"].read_text(encoding="utf-8"))
    check.assertTrue(stored["chunks"] == chunks and stored["statistics"] == merged["split_stats"], "JSON 备份与状态不一致")
    logger.info("[run_integration] 节点衔接、图片摘要、切片完整性和 JSON 校验通过")

    with requests.Session() as session:
        session.trust_env = False
        for index, item in enumerate(results, 1):
            digest = hashlib.sha256()
            size = 0
            with session.get(item["url"], timeout=(10, 60), allow_redirects=False, stream=True) as response:
                check.assertTrue(response.status_code == 200, "MinIO 图片链接未返回 HTTP 200")
                for data in response.iter_content(1024 * 1024):
                    size += len(data)
                    check.assertTrue(size <= image_config.max_image_bytes, "MinIO 返回的图片超过限制")
                    digest.update(data)
            check.assertTrue(digest.hexdigest() == item["sha256"], "远程图片与本地图片哈希不一致")
            logger.info("[run_integration] MinIO 链接读取与哈希校验通过 | 进度=%d/%d", index, len(results))
    report = {
        "status": "PASS", "source_path": str(source), "node_order": order,
        "image_references": reference_count, "unique_images": len(results),
        "verified_image_links": len(results), "chunks": len(chunks),
        "markdown_chars": len(updated), "markdown_path": str(merged["markdown_path"]),
        "chunk_json_path": str(merged["chunk_json_path"]),
        "split_warnings": merged.get("split_warnings", []),
        "original_unchanged": True, "full_text_preserved": True,
    }
    report_path = run_dir / "integration_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("[run_integration] PASS | 独立图片=%d | 切片=%d | 报告=%s", len(results), len(chunks), report_path)
    return report_path


def main() -> int:
    """检查 .env、导入和 MD 条件，显式运行真实服务测试，返回进程退出码。"""
    parser = argparse.ArgumentParser(description="node_md_img 与文档切分的真实集成测试")
    parser.add_argument("--live", action="store_true", help="调用真实模型并向 MinIO 写入测试图片")
    parser.add_argument("--md", type=Path, default=PROJECT_ROOT / "tests/fixtures/md_img_split.md")
    parser.add_argument("--env-file", type=Path, default=PROJECT_ROOT / ".env")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "outputs/integration")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    args = parser.parse_args()
    if not args.live:
        parser.error("真实集成测试需要 --live；会调用模型和上传图片，普通本地检查不会自动触发")
    try:
        configure_logging(args.output_dir, args.log_level)
        if not args.env_file.is_file():
            raise ValueError("测试条件不满足：找不到 .env 文件")
        load_dotenv(args.env_file, override=False)
        from image_processing import load_image_config
        from kb.import_process.node_md_img import node_md_img
        from kb.import_process.node_document_split import SplitConfig

        config = load_image_config()
        if not callable(node_md_img):
            raise ValueError("测试条件不满足：node_md_img 不可调用")
        if not args.md.is_file():
            raise ValueError("测试条件不满足：测试 Markdown 不存在")
        logger.info("[integration] .env 配置验证通过、测试 MD 存在、node_md_img 导入成功")
        report_path = run_integration(args.md, args.output_dir.resolve(), config, SplitConfig())
    except Exception as exc:
        locations = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}"
                                for frame in traceback.extract_tb(exc.__traceback__))
        logger.error("[integration] FAIL | 异常类型=%s | 位置=%s", type(exc).__name__, locations)
        print(f"测试未通过 | 异常类型={type(exc).__name__} | 位置={locations}", file=sys.stderr)
        return 1
    print(f"集成测试通过，报告：{report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
