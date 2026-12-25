"""截图范围内节点的命令行入口。"""

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from workflow import run_initial_nodes
from state import WorkflowState
from workflow_logging import configure_logging


def main() -> int:
    """收集文件路径和解析选项，执行节点并显示结果位置。"""
    load_dotenv(Path(__file__).resolve().parent / ".env", override=False)
    parser = argparse.ArgumentParser(description="掌柜智库：任务分发与 PDF 结构化解析")
    parser.add_argument("file", type=Path, help="PDF 或 Markdown 本地文件路径")
    parser.add_argument("--output-dir", type=Path, default=Path("outputs"), help="PDF 解析输出目录")
    parser.add_argument("--mineru-executable", default="mineru-kit", help="MinerU 4.x 程序名称或路径")
    parser.add_argument("--timeout", type=float, default=1800, help="PDF 解析等待秒数")
    parser.add_argument("--tier", choices=["basic", "standard"], default=os.getenv("MINERU_TIER", "basic"), help="默认 basic，适合 CPU")
    parser.add_argument("--api-url", default=os.getenv("MINERU_API_URL"), help="自部署 MinerU 服务根地址")
    parser.add_argument("--local", action="store_true", help="显式使用本地引擎，不读取服务器地址")
    parser.add_argument("--process-images", action="store_true", help="追加图片理解和 MinIO 上传节点，需要视觉模型及存储配置")
    parser.add_argument("--split-document", action="store_true", help="追加按标题、段落和句子切分的节点，保存切片 JSON")
    parser.add_argument("--recognize-item", action="store_true", help="追加主体识别、实体向量和 Milvus 保存；自动启用文档切分")
    parser.add_argument("--chunk-size", type=int, default=1200, help="切片目标最大字符数，完整结构可超出")
    parser.add_argument("--chunk-min-size", type=int, default=200, help="同标题内尝试合并的最小字符数")
    parser.add_argument("--file-title", help="文档标题，默认使用原始文件名")
    parser.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO", help="日志详细程度")
    parser.add_argument("--log-file", type=Path, help="日志文件位置，默认 outputs/logs 下的独立文件")
    args = parser.parse_args()
    state = WorkflowState(source_path=args.file)
    if args.file_title is not None:
        state["file_title"] = args.file_title
    try:
        log_path = configure_logging(args.output_dir, args.log_level, args.log_file)
        print(f"运行日志：{log_path}", flush=True)
        split_config = None
        if args.split_document or args.recognize_item:
            from kb.import_process.node_document_split import SplitConfig

            split_config = SplitConfig(max_chars=args.chunk_size, min_chars=args.chunk_min_size)
        image_config = None
        if args.process_images:
            try:
                from image_processing import load_image_config
            except ImportError:
                raise RuntimeError("请先安装 requirements-images.txt 中的图片节点依赖") from None
            image_config = load_image_config()
        item_config = None
        if args.recognize_item:
            from kb.import_process.item_services import load_item_config

            item_config = load_item_config()
        result = run_initial_nodes(
            state,
            args.output_dir,
            mineru_executable=args.mineru_executable,
            timeout_seconds=args.timeout,
            tier=args.tier,
            api_url=None if args.local else args.api_url,
            api_key=os.getenv("MINERU_API_KEY", ""),
            image_config=image_config,
            split_config=split_config,
            item_config=item_config,
        )
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f"处理失败：{exc}\n")
    print(f"原始文件：{result['source_path']}")
    print(f"文件类型：{result['file_type']}")
    print(f"Markdown：{result['markdown_path']}")
    print(f"资源目录：{result['asset_base_dir']}")
    print(f"正文字符数：{len(result['markdown'])}")
    if args.process_images:
        print(f"处理图片数（已去重）：{len(result.get('image_results', []))}")
        for warning in result.get("image_warnings", []):
            print(f"提示：{warning}")
    if args.split_document or args.recognize_item:
        stats = result["split_stats"]
        print(f"切片数量：{stats['total_chunks']}，最短/最长：{stats['min_chars']}/{stats['max_chars']} 字符")
        print(f"切片 JSON：{result['chunk_json_path']}")
        for warning in result.get("split_warnings", []):
            print(f"切分提示：{warning}")
    if args.recognize_item:
        print(f"识别主体：{result['item_name']}（来源：{result['item_recognition_source']}）")
        print(f"主体入库状态：{result['item_storage_status']}")
        print(f"主体结果：{result['item_result_path']}")
        if result.get("chunk_embedding_stats"):
            vectors = result["chunk_embedding_stats"]
            print(f"切片向量：{result['chunk_embedding_status']}，成功 {vectors['succeeded']}/{vectors['total']}，失败 {vectors['failed']}")
        if result.get("chunk_storage_stats"):
            storage = result["chunk_storage_stats"]
            print(f"切片入库：{result['chunk_storage_status']}，确认 {storage['stored']}/{storage['total']}，失败 {storage['failed']}，跳过 {storage['skipped']}")
        for warning in result.get("item_warnings", []):
            print(f"主体提示：{warning}")
        if result.get("milvus_import_status"):
            print(f"最终入库：{result['milvus_import_status']}，旧片清理：{result['chunk_cleanup_status']}")
            print(f"入库备份：{result['milvus_import_result_path']}")
        for warning in result.get("milvus_import_warnings", []):
            print(f"入库提示：{warning}")
        if result.get("item_missing_settings"):
            print("待补充配置：" + "、".join(result["item_missing_settings"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
