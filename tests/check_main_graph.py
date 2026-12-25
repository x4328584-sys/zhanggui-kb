"""主图离线测试：真实LangGraph/读取/切分/版本入库，外部服务用可控替身。"""
from copy import deepcopy
from contextlib import ExitStack
from dataclasses import replace
import importlib
import json
import logging
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import main_graph
from kb.import_process.node_document_split import SplitConfig
from kb.import_process.node_item_name_recognition import build_item_update
from workflow_logging import configure_logging
from check_milvus_versions import MemoryClient, settings, state as fixture

check=TestCase()
passed=[]


def recognize_fixture(state,**kwargs):
    update=build_item_update(state,fixture["item_name"],[],"llm")
    for chunk in update["chunks"]:
        chunk.update(dense_vector=[1.]+[0.]*1023,sparse_vector={7:.5})
    count=len(update["chunks"])
    update.update(item_storage_status="stored",item_missing_settings=[],item_warnings=[],
                  chunk_embedding_status="complete",chunk_embedding_stats={"total":count,"succeeded":count,"failed":0},
                  chunk_embedding_failed_ids=[])
    return update


def run_checks():
    with tempfile.TemporaryDirectory() as temporary, ExitStack() as cleanup:
        cleanup.callback(logging.shutdown)
        root=Path(temporary)
        image_config=SimpleNamespace(requests_per_minute=30, vl_base_url='https://graph-test.example/v1',
                                     vl_api_key='fake-test-key', vl_model='test-vision')
        for kind in ("markdown","pdf"):
            out=root/kind; out.mkdir()
            log=configure_logging(out)
            source=out/("document.pdf" if kind=="pdf" else "source.md")
            md=out/"parsed.md" if kind=="pdf" else source
            md.write_text("# 配置说明\n\n配置网关并完成设备通信。\n\n## 安装\n\n连接设备后进行设置。",encoding="utf-8")
            if kind=="pdf": source.write_bytes(b"%PDF-1.7\nfixture")
            original=source.read_bytes()
            conf=replace(settings,milvus_version_db=str(out/"versions.sqlite3"))
            client=MemoryClient()
            initial={"source_path":source}
            before=deepcopy(initial)
            with patch("kb.import_process.node_item_name_recognition.node_item_name_recognition",side_effect=recognize_fixture), \
                 patch("kb.import_process.node_md_img.node_md_img",return_value={"image_results":[],"image_warnings":[]}), \
                 patch.object(main_graph.milvus_client,"get_client",return_value=client), \
                 patch("nodes.parse_pdf",return_value={"markdown":md.read_bytes().decode("utf-8"),
                                                       "markdown_path":md,"asset_base_dir":out}) as pdf:
                result=main_graph.run_main_graph(initial,out,image_config=image_config,item_config=conf,
                    split_config=SplitConfig(max_chars=1200,min_chars=1),api_url="http://test.invalid")
                check.assertEqual(pdf.call_count,1 if kind=="pdf" else 0)
                report=json.loads((out/"main_graph_report.json").read_text(encoding="utf-8"))
                check.assertEqual(report["status"],"PASS")
                check.assertEqual(len(report["completed_nodes"]),6)
                check.assertEqual(report["checks"]["readback_count"],len(result["chunks"]))
                check.assertEqual(initial,before); check.assertEqual(source.read_bytes(),original)
                for invalid in ("fallback","partial","wrong_version"):
                    broken=deepcopy(result)
                    if invalid=="fallback": broken["item_recognition_source"]="fallback"
                    elif invalid=="partial": broken["chunk_embedding_status"]="partial"
                    else: broken["chunks"][0]["import_version"]="0"*32
                    with check.assertRaises(ValueError):
                        main_graph.verify_main_graph_result(broken,report["completed_nodes"],conf)
            text=log.read_text(encoding="utf-8")
            check.assertIn("进度=6/6",text); check.assertIn("全流程完成",text)
            check.assertNotIn("连接设备后进行设置",text)
            passed.append(kind+"分支、6节点、图状态合并、入库回读、检索、日志、降级结果拒绝")

        out=root/"failure"; out.mkdir(); log=configure_logging(out)
        source=out/"source.md"; source.write_text("# 测试\n正文",encoding="utf-8")
        conf=replace(settings,milvus_version_db=str(out/"versions.sqlite3"))
        with patch("kb.import_process.node_md_img.node_md_img",side_effect=RuntimeError("SECRET_TEST_ERROR")), \
             patch("kb.import_process.node_item_name_recognition.node_item_name_recognition") as later:
            with check.assertRaises(RuntimeError) as caught:
                main_graph.run_main_graph({"source_path":source},out,image_config=image_config,item_config=conf)
            later.assert_not_called()
        report=json.loads((out/"main_graph_report.json").read_text(encoding="utf-8"))
        check.assertEqual(report["status"],"FAIL")
        check.assertEqual(report["completed_nodes"],["dispatch_task","read_markdown"])
        check.assertNotIn("SECRET_TEST_ERROR",str(caught.exception)+json.dumps(report)+log.read_text(encoding="utf-8"))
        check.assertFalse((out/"main_graph_report.json.part").exists())
        passed.append("异常停止下游、FAIL报告与阶段保留、错误正文不泄漏")
        cli_root=root/"cli_failure"
        with patch.object(main_graph,"load_dotenv"), \
             patch.object(main_graph,"load_item_config",return_value=replace(settings,milvus_uri="")), \
             patch.object(main_graph.milvus_client,"close"), \
             patch.object(sys,"argv",["main_graph.py",str(source),"--output-dir",str(cli_root)]):
            check.assertEqual(main_graph.main(),1)
        cli_reports=list(cli_root.glob("main_graph_*/main_graph_report.json"))
        check.assertEqual(len(cli_reports),1)
        check.assertEqual(json.loads(cli_reports[0].read_text(encoding="utf-8"))["failed_stage"],"configuration")
        passed.append("CLI缺配置退出1并保存configuration失败报告")
    for name in passed: print("PASS:",name)
    print("PASS groups:",len(passed))


if __name__=="__main__": run_checks()

