"""主图完整调用与验收入口：复用既有 StateGraph，日志不输出完整状态。"""
import argparse
from contextvars import copy_context
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
from threading import Event, Thread
import time
from collections.abc import Callable

from dotenv import load_dotenv
from image_processing import load_image_config
from kb.import_process.item_services import load_item_config, missing_item_settings
from kb.import_process.node_document_split import SplitConfig
from kb.milvus_client import milvus_client, hybrid_search, build_hybrid_search_requests, _sdk_operation
from kb.milvus_filters import build_milvus_string_eq_filter
from kb.milvus_versions import VersionRegistry
from state import WorkflowState
from workflow import build_workflow
from workflow_logging import logger, log_step, configure_logging

ROOT = Path(__file__).resolve().parent


@log_step
def build_main_graph(output_dir, *, image_config, item_config, split_config=None,
                     api_url=None, api_key="", tier="basic", timeout_seconds=1800):
    """开启所有已实现节点；不复制节点或重写条件边，不在导入模块时连接服务。"""
    return build_workflow(output_dir, image_config=image_config, item_config=item_config,
        split_config=split_config or SplitConfig(), api_url=api_url, api_key=api_key,
        tier=tier, timeout_seconds=timeout_seconds)


@log_step
def verify_main_graph_result(state, completed, settings):
    """校验全链路输出、磁盘备份和当前版本回读，再做一次真实双路检索。"""
    branch = "parse_pdf" if state.get("file_type") == "pdf" else "read_markdown"
    expected = ["dispatch_task", branch, "process_images", "node_document_split",
                "node_item_name_recognition", "node_import_milvus"]
    if completed != expected:
        raise ValueError("主图节点执行顺序不完整")
    chunks = state.get("chunks", [])
    count = len(chunks)
    if (not count or state.get("split_stats", {}).get("total_chunks") != count
            or state.get("item_recognition_source") != "llm"
            or state.get("item_storage_status") != "stored"
            or state.get("chunk_embedding_status") != "complete"
            or state.get("chunk_storage_status") != "stored"
            or state.get("milvus_import_status") != "complete"
            or state.get("chunk_storage_stats", {}).get("stored") != count
            or state.get("chunk_embedding_stats", {}).get("succeeded") != count):
        raise ValueError("主图结果尚未完整成功，不能作为完整验收通过")
    if state.get("image_warnings") or state.get("item_missing_settings"):
        raise ValueError("图片存在未处理提示或配置缺失，不能作为完整验收通过")
    version = state["milvus_import_version"]
    ids = set()
    for chunk in chunks:
        if (type(chunk.get("pk")) is not int or chunk["pk"] in ids
                or not isinstance(chunk.get("chunk_id"), str)
                or chunk["chunk_id"] != chunk.get("source_chunk_id")
                or chunk.get("import_version") != version or not chunk.get("source_chunk_id")
                or chunk.get("task_id") != state["task_id"] or chunk.get("item_name") != state["item_name"]
                or len(chunk.get("dense_vector", [])) != 1024 or not chunk.get("sparse_vector")):
            raise ValueError("最终切片字段或向量不完整")
        ids.add(chunk["pk"])
    if set(state.get("chunk_storage_record_ids", [])) != ids:
        raise ValueError("状态中的存储ID与切片不一致")
    markdown_path = Path(state["markdown_path"])
    with markdown_path.open(encoding="utf-8-sig", newline="") as stream:
        persisted_markdown = stream.read()
    if persisted_markdown != state["markdown"]:
        raise ValueError("Markdown落盘内容与状态不一致")
    if state.get("image_results") and not Path(state["image_manifest_path"]).is_file():
        raise ValueError("图片清单未保存")
    backup = json.loads(Path(state["milvus_import_result_path"]).read_text(encoding="utf-8"))
    if (backup.get("milvus_import_version") != version
            or {c["pk"] for c in backup.get("chunks", [])} != ids):
        raise ValueError("候选备份与发布结果不一致")
    client = milvus_client.get_client(settings)
    registry = VersionRegistry(settings)
    registry.bootstrap(client)
    records = {}
    with registry.search_filter() as active, _sdk_operation("main_graph_readback"):
        iterator = client.query_iterator(settings.milvus_chunk_collection,
            filter=f'({build_milvus_string_eq_filter("item_name",state["item_name"])}) and ({active})',
            output_fields=["pk","source_chunk_id","task_id","metadata"],batch_size=512,
            consistency_level="Strong",timeout=settings.timeout)
        try:
            while batch := iterator.next():
                for row in batch:
                    if row["pk"] in records: raise ValueError("回读出现重复主键")
                    records[row["pk"]] = row
                logger.info("[verify_main_graph_result] 生效版本回读 | 已读=%d | 预期=%d",len(records),count)
        finally:
            iterator.close()
    if set(records) != ids:
        raise ValueError("生效版本已改变或存储记录不完整")
    for chunk in chunks:
        row = records[chunk["pk"]]
        if (row["metadata"].get("import_version") != version or row["source_chunk_id"] != chunk["source_chunk_id"]
                or row["task_id"] != state["task_id"]):
            raise ValueError("回读切片关联不一致")
    probe = chunks[0]
    reqs = build_hybrid_search_requests(probe["dense_vector"],probe["sparse_vector"],
        dense_params={"metric_type":"IP"},expr=build_milvus_string_eq_filter("item_name",state["item_name"]),limit=5)
    hits = hybrid_search(client,settings.milvus_chunk_collection,reqs,version_settings=settings,
                         output_fields=["pk"],timeout=settings.timeout)
    if not hits or not hits[0] or not {hit["pk"] for hit in hits[0]} <= ids:
        raise ValueError("生效切片混合检索未通过")
    logger.info("[verify_main_graph_result] 验收通过 | 切片=%d | 图片=%d | Dense维度=1024 | 检索命中=%d",
                count,len(state.get("image_results",[])),len(hits[0]))
    return {"chunks":count,"images":len(state.get("image_results",[])),"dense_dimension":1024,
            "readback_count":len(records),"hybrid_hits":len(hits[0]),"active_version":version}


@log_step
def save_main_graph_report(report, output_dir):
    """只保存允许的计数、阶段和位置；原子写入成功或失败报告，不写全文状态。"""
    path = Path(output_dir)/"main_graph_report.json"
    temporary = path.with_suffix(".json.part")
    try:
        with temporary.open("w",encoding="utf-8") as stream:
            json.dump(report,stream,ensure_ascii=False,indent=2,allow_nan=False)
            stream.flush(); os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    logger.info("[save_main_graph_report] 报告已保存 | 路径=%s",path)
    return path


@log_step
def run_main_graph(state: WorkflowState, output_dir, *, image_config, item_config,
                   split_config=None, api_url=None, api_key="", tier="basic", timeout_seconds=1800,
                   progress_callback: Callable[[str, str], None] | None = None):
    """消费真实图的updates/values流；验证后返回最终共享状态，失败也保存安全报告。"""
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True,exist_ok=True)
    report = {"schema_version":1,"status":"RUNNING","completed_nodes":[],"node_timings":[]}
    started = time.monotonic()
    finished = Event()
    def heartbeat():
        while not finished.wait(15):
            logger.info("[main_graph] 主图运行中 | 累计耗时=%.1fs",time.monotonic()-started)
    worker = Thread(target=copy_context().run,args=(heartbeat,),daemon=True)
    worker.start()
    last = started
    stage = "prepare"
    try:
        initial = deepcopy(state)
        if Path(initial["source_path"]).suffix.lower() == ".pdf" and not api_url:
            raise ValueError("主图PDF测试需要MinerU API地址")
        graph = build_main_graph(root,image_config=image_config,item_config=item_config,split_config=split_config,
                                api_url=api_url,api_key=api_key,tier=tier,timeout_seconds=timeout_seconds)
        branch = "parse_pdf" if Path(initial["source_path"]).suffix.lower() == ".pdf" else "read_markdown"
        sequence = ["dispatch_task", branch, "process_images", "node_document_split",
                    "node_item_name_recognition", "node_import_milvus"]
        if progress_callback:
            progress_callback(sequence[0], "running")
        stage = "execute"
        final_state = None
        for mode,event in graph.stream(initial,stream_mode=["updates","values"]):
            if mode == "values":
                final_state = event
            elif mode == "updates":
                for node in event:
                    now = time.monotonic()
                    report["completed_nodes"].append(node)
                    report["node_timings"].append({"node":node,"elapsed_seconds":round(now-last,3)})
                    logger.info("[main_graph] 节点完成 | 进度=%d/6 | 节点=%s | 阶段耗时=%.2fs",
                                len(report["completed_nodes"]),node,now-last)
                    last = now
                    if progress_callback:
                        progress_callback(node, "done")
                        index = len(report["completed_nodes"])
                        if index < len(sequence):
                            progress_callback(sequence[index], "running")
        if initial != state: raise ValueError("图执行修改了输入状态")
        stage = "verify"
        if progress_callback:
            progress_callback("verify_result", "running")
        report["checks"] = verify_main_graph_result(final_state,report["completed_nodes"],item_config)
        report.update(status="PASS",task_id=final_state["task_id"],
                      markdown_path=str(final_state["markdown_path"]),
                      chunk_backup_path=str(final_state["milvus_import_result_path"]),
                      elapsed_seconds=round(time.monotonic()-started,3))
        stage = "report"
        save_main_graph_report(report,root)
        if progress_callback:
            progress_callback("verify_result", "done")
        logger.info("[main_graph] 全流程完成 | 状态=PASS | 节点=%d | 总耗时=%.2fs",
                    len(report["completed_nodes"]),report["elapsed_seconds"])
        return final_state
    except Exception as error:
        report.update(status="FAIL",failed_stage=stage,error_type=type(error).__name__,
                      elapsed_seconds=round(time.monotonic()-started,3))
        try: save_main_graph_report(report,root)
        except Exception as report_error:
            logger.error("[main_graph] 失败报告保存失败 | 异常类型=%s",type(report_error).__name__)
        # 不向终端传播模型、API、SDK的原始异常正文。
        raise RuntimeError(f"主图测试失败，阶段={stage}；请查看运行目录日志") from None
    finally:
        finished.set(); worker.join()


def main():
    """加载.env并执行全流程；独立运行目录存日志/报告，失败返回非零退出码。"""
    load_dotenv(ROOT/".env",override=False)
    parser = argparse.ArgumentParser(description="主图全部已实现节点的真实调用与验收")
    parser.add_argument("file",type=Path)
    parser.add_argument("--output-dir",type=Path,default=ROOT/"outputs")
    parser.add_argument("--timeout",type=float,default=1800)
    parser.add_argument("--chunk-size",type=int,default=1200)
    parser.add_argument("--chunk-min-size",type=int,default=200)
    parser.add_argument("--log-level",choices=["DEBUG","INFO","WARNING","ERROR"],default="INFO")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True,exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="main_graph_",dir=args.output_dir)).resolve()
    log_path = configure_logging(run_dir,args.log_level)
    print(f"运行目录：{run_dir}",flush=True)
    try:
        item_config = load_item_config()
        missing = missing_item_settings(item_config)
        if missing:
            logger.error("[main_graph_cli] 缺少配置项：%s", "、".join(missing))
            raise ValueError("主图必需配置缺失")
        run_main_graph(WorkflowState(source_path=args.file),run_dir,
            image_config=load_image_config(),item_config=item_config,
            split_config=SplitConfig(max_chars=args.chunk_size,min_chars=args.chunk_min_size),
            api_url=os.getenv("MINERU_API_URL"),api_key=os.getenv("MINERU_API_KEY",""),
            tier=os.getenv("MINERU_TIER","basic"),timeout_seconds=args.timeout)
    except Exception as error:
        logger.error("[main_graph_cli] 执行失败 | 异常类型=%s",type(error).__name__)
        if not (run_dir/"main_graph_report.json").exists():
            try:
                save_main_graph_report({"schema_version":1,"status":"FAIL","failed_stage":"configuration",
                    "error_type":type(error).__name__,"completed_nodes":[],"node_timings":[]},run_dir)
            except Exception as report_error:
                logger.error("[main_graph_cli] 配置失败报告未保存 | 异常类型=%s",type(report_error).__name__)
        print(f"FAIL；请查看日志：{log_path}"); return 1
    finally:
        try: milvus_client.close()
        except Exception as close_error:
            logger.warning("[main_graph_cli] 连接关闭失败 | 异常类型=%s",type(close_error).__name__)
    print(f"PASS；日志：{log_path}\n报告：{run_dir/'main_graph_report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

