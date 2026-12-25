"""主体节点与真实 LangGraph 回归检查；模拟外部模型和 Milvus，不依赖 .env。"""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import MagicMock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kb.import_process.item_services import (
    ItemRecognitionConfig, embed_item_name, ensure_item_collection, item_collection_schema,
    load_item_config, milvus_request, missing_item_settings, post_service_json, upsert_item_record,
)
from kb.import_process.node_item_name_recognition import (
    build_item_context, build_item_update, node_item_name_recognition, normalize_item_name,
    parse_item_response, recognize_item_name,
)
from kb.import_process.node_document_split import SplitConfig, node_document_split
from workflow import build_workflow, run_initial_nodes


def response(body, status=200, headers=None):
    """模拟 HTTP 响应，供重试、解析和鉴权边界测试使用。"""
    result = MagicMock(status_code=status, headers=headers or {})
    result.__enter__.return_value = result
    result.json.return_value = body
    return result


def collection_description(settings):
    """按官方 REST Describe 结构生成测试响应，不代替真实服务器验收。"""
    spec = item_collection_schema(settings)
    return {"description": spec["description"], "autoId": False, "enableDynamicField": False,
            "fields": [{"name": entry["fieldName"], "type": entry["dataType"],
                        "primaryKey": entry.get("isPrimary", False),
                        "params": [{"key": key, "value": str(value)} for key, value in entry.get("elementTypeParams", {}).items()]}
                       for entry in spec["schema"]["fields"]],
            "indexes": [{"fieldName": entry["fieldName"], "metricType": entry["metricType"]} for entry in spec["indexParams"]]}


check = TestCase()
passed = []
settings = ItemRecognitionConfig(llm_base="https://llm.example/v1", llm_key="SECRET-LLM",
                                 embedding_base="https://embed.example/v1", embedding_key="SECRET-EMBED",
                                 embedding_model="test-embedding", embedding_dimension=3,
                                 milvus_uri="http://milvus.example:19530", milvus_token="SECRET-DB")
loaded = load_item_config({"OPENAI_API_BASE": settings.llm_base, "OPENAI_API_KEY": "shared",
                           "LLM_DEFAULT_MODEL": "qwen-flash", "ITEM_LLM_API_KEY": "override"})
check.assertEqual(loaded.llm_key, "override")
check.assertEqual(loaded.embedding_key, "")
check.assertIn("EMBEDDING_DIMENSION", missing_item_settings(loaded))
check.assertEqual(missing_item_settings(settings), [])
for secret in (settings.llm_key, settings.embedding_key, settings.milvus_token):
    check.assertNotIn(secret, repr(settings))
for wrong in ({"first_k": 0}, {"first_k": True}, {"context_chars": 0}, {"temperature": float("nan")},
              {"embedding_dimension": -1}, {"milvus_collection": 'bad"name'}, {"timeout": 0},
              {"llm_base": "https://user:password@llm.example/v1"}):
    with check.assertRaises(ValueError):
        replace(settings, **wrong)
passed.append("配置复用/缺项汇总/敏感字段隐藏/参数与端点校验")

check.assertEqual(normalize_item_name(" ＡＢＣ  网关 "), "ABC 网关")
check.assertEqual(parse_item_response('```json\n{"item_name":"产品A","aliases":["A","a","产品A"]}\n```'), ("产品A", ["A"]))
for bad in ('', '[]', '{"item_name":""}', '{"item_name":4}', '{"item_name":"A","aliases":"B"}', 'not json'):
    with check.assertRaises(ValueError):
        parse_item_response(bad)
passed.append("实体Unicode归一化/JSON围栏/别名去重/空值和错误格式拒绝")

session = MagicMock()
session.post.side_effect = [response({}, 429, {"Retry-After": "2"}), response({"ok": True})]
with patch("kb.import_process.item_services.time.sleep") as sleeper:
    check.assertEqual(post_service_json(session, "https://test.example", "secret", {}, settings, "test"), {"ok": True})
    sleeper.assert_called_once_with(2)
check.assertFalse(session.post.call_args.kwargs["allow_redirects"])
for status in (301, 401, 403):
    session.post.side_effect = None
    session.post.return_value = response({}, status)
    session.post.reset_mock()
    with check.assertRaises(RuntimeError):
        post_service_json(session, "https://test.example", "secret", {}, settings, "test")
    check.assertEqual(session.post.call_count, 1)
session.post.side_effect = requests.ConnectionError("SECRET request URL")
with patch("kb.import_process.item_services.time.sleep"):
    with check.assertRaisesRegex(RuntimeError, "重试耗尽"):
        post_service_json(session, "https://test.example", "secret", {}, settings, "test")
passed.append("HTTP429和网络重试/401不重试/拒绝重定向/异常不传播请求内容")

with tempfile.TemporaryDirectory(prefix="zhanggui_items_") as temporary:
    root = Path(temporary)
    source = root / "产品测试.md"
    text = '# 产品A\n\n产品A 是智能网关。\n\n![设备摘要](https://storage.example/a?X-Amz-Signature=PRIVATE_SIGNATURE)\n\n## 第二章\n设备配置。\n\n## 第三章\nTAIL_NOT_SELECTED\n'
    source.write_bytes(text.encode("utf-8"))
    state = {"task_id": "item-test", "source_path": source, "file_title": "产品A说明书", "markdown_path": source, "markdown": text}
    state.update(node_document_split(state, output_dir=root))
    context = build_item_context(state, replace(settings, first_k=1, context_chars=256))
    check.assertNotIn("PRIVATE_SIGNATURE", context)
    check.assertNotIn("TAIL_NOT_SELECTED", context)
    check.assertIn("设备摘要", context)
    check.assertLessEqual(len(context), 256)
    for invalid in ({}, {**state, "chunks": []}, {**state, "file_title": " "},
                    {**state, "chunks": [state["chunks"][0], state["chunks"][0]]}):
        with check.assertRaises(ValueError):
            build_item_context(invalid, settings)
    passed.append("前K切片/字符上限/保留图片摘要但去签名链接/无效共享状态拒绝")

    session = MagicMock()
    with patch("kb.import_process.node_item_name_recognition.post_service_json", return_value={"choices": [{"message": {"content": '{"item_name":"产品A","aliases":["A"]}'}}]}):
        name, aliases, origin, warnings = recognize_item_name(state["file_title"], context, settings, session)
    check.assertEqual((name, aliases, origin, warnings), ("产品A", ["A"], "llm", []))
    for payload in ({}, {"choices": [{"message": {"content": ''}}]}):
        with patch("kb.import_process.node_item_name_recognition.post_service_json", return_value=payload) as requester, patch("kb.import_process.node_item_name_recognition.time.sleep"):
            result = recognize_item_name(state["file_title"], context, settings, session)
        check.assertEqual(result[2], "fallback")
        check.assertEqual(result[0], state["file_title"])
        check.assertEqual(requester.call_count, 2)
    with patch("kb.import_process.node_item_name_recognition.post_service_json", side_effect=RuntimeError("failed")):
        check.assertEqual(recognize_item_name(state["file_title"], context, settings, session)[2], "fallback")
    passed.append("真实识别结果解析/空值格式重试/模型故障标题兜底")

    before = deepcopy(state)
    with patch("kb.import_process.node_item_name_recognition.recognize_item_name", return_value=("产品A", ["A"], "llm", [])), patch("kb.import_process.node_item_name_recognition.embed_item_name") as embedding, patch("kb.import_process.node_item_name_recognition.upsert_item_record") as store:
        pending = node_item_name_recognition(state, settings=loaded, output_dir=root)
    embedding.assert_not_called()
    store.assert_not_called()
    check.assertEqual(state, before)
    check.assertEqual(pending["item_storage_status"], "pending_config")
    check.assertIsNone(pending["item_dense_vector"])
    check.assertFalse(pending["item_sparse"]["generated"])
    check.assertEqual("".join(chunk["content"] for chunk in pending["chunks"]), text)
    check.assertEqual(json.loads(pending["item_result_path"].read_text(encoding="utf-8"))["chunks"], pending["chunks"])
    check.assertNotEqual(pending["chunk_json_path"], state["chunk_json_path"])
    update = build_item_update(state, "产品A", ["A"], "llm")
    check.assertEqual(update["item_id"], pending["item_id"])
    check.assertEqual(update["item_document_id"], pending["item_document_id"])
    update["chunks"][0]["heading_path"][0]["title"] = "changed"
    check.assertEqual(state, before)
    passed.append("缺配置不伪造入库/共享状态不变/切片深复制/稳定ID/备份更新且保留旧JSON")

    good_vector = {"data": [{"index": 0, "embedding": [0.1, -0.2, 0.3]}]}
    with patch("kb.import_process.item_services.post_service_json", return_value=good_vector):
        check.assertEqual(embed_item_name("产品A", settings, session), [0.1, -0.2, 0.3])
    for vector in ([0, 0, 0], [True, 0, 1], [float("nan"), 0, 1], [1, 2], [1e39, 0, 1]):
        with patch("kb.import_process.item_services.post_service_json", return_value={"data": [{"index": 0, "embedding": vector}]}):
            with check.assertRaises(RuntimeError):
                embed_item_name("产品A", settings, session)
    passed.append("Dense向量数量/维度/有限数值/非零校验")

    description = collection_description(settings)
    with patch("kb.import_process.item_services.milvus_request", side_effect=[{"has": False}, {}, description]) as api:
        ensure_item_collection(settings, session)
    create_kwargs = api.call_args_list[1].kwargs
    check.assertEqual(create_kwargs["schema"]["functions"][0]["type"], "BM25")
    check.assertEqual(create_kwargs["schema"]["autoID"], False)
    check.assertIn("description", create_kwargs)
    with patch("kb.import_process.item_services.milvus_request", side_effect=[{"has": False}, RuntimeError("race"), {"has": True}, description]):
        ensure_item_collection(settings, session)
    for bad_description in ({**description, "description": "foreign"}, {**description, "indexes": []}):
        with patch("kb.import_process.item_services.milvus_request", side_effect=[{"has": True}, bad_description]):
            with check.assertRaises(RuntimeError):
                ensure_item_collection(settings, session)
    wrong_dimension = deepcopy(description)
    next(entry for entry in wrong_dimension["fields"] if entry["name"] == "dense")["params"] = [{"key": "dim", "value": "4"}]
    with patch("kb.import_process.item_services.milvus_request", side_effect=[{"has": True}, wrong_dimension]):
        with check.assertRaisesRegex(RuntimeError, "维度"):
            ensure_item_collection(settings, session)
    with patch("kb.import_process.item_services.post_service_json", return_value={"code": 401, "message": "secret"}):
        with check.assertRaises(RuntimeError):
            milvus_request(session, settings, "collections/has")
    passed.append("Milvus Dense+BM25 schema/并发创建恢复/模型与维度不匹配拒绝/业务错误识别")

    record = {"id": "a" * 64, "item_id": "b" * 64, "item_name": "产品A", "file_title": "标题",
              "source_path": str(source), "search_text": "产品A", "dense": [1, 0, 0], "metadata": {"chunk_ids": ["one"]}}
    with patch("kb.import_process.item_services.ensure_item_collection"), patch("kb.import_process.item_services.milvus_request", return_value={"upsertCount": 1, "upsertIds": [record["id"]]}) as api:
        upsert_item_record(record, settings, session)
        upsert_item_record(record, settings, session)
    check.assertEqual(api.call_args_list[0].kwargs["data"], api.call_args_list[1].kwargs["data"])
    check.assertNotIn("sparse", api.call_args.kwargs["data"][0])
    with patch("kb.import_process.item_services.ensure_item_collection"), patch("kb.import_process.item_services.milvus_request", return_value={"upsertCount": 0}):
        with check.assertRaises(RuntimeError):
            upsert_item_record(record, settings, session)
    passed.append("稳定文档主键upsert幂等/服务端生成Sparse/写入回执校验")

    with patch("kb.import_process.node_item_name_recognition.recognize_item_name", return_value=("产品A", [], "llm", [])), patch("kb.import_process.node_item_name_recognition.embed_item_name", return_value=[1, 0, 0]), patch("kb.import_process.node_item_name_recognition.upsert_item_record") as store:
        complete = node_item_name_recognition(state, settings=settings, output_dir=root)
        check.assertEqual(complete["item_storage_status"], "stored")
        check.assertTrue(complete["item_sparse"]["generated"])
        store.side_effect = RuntimeError("unknown write status")
        failed = node_item_name_recognition(state, settings=settings, output_dir=root)
        check.assertEqual(failed["item_storage_status"], "failed")
        check.assertFalse(failed["item_sparse"]["generated"])
        check.assertEqual(failed["item_name"], "产品A")
    with patch("kb.import_process.node_item_name_recognition.recognize_item_name", return_value=("产品A", [], "llm", [])), patch("kb.import_process.node_item_name_recognition.embed_item_name", side_effect=RuntimeError("embedding failed")), patch("kb.import_process.node_item_name_recognition.upsert_item_record") as store:
        failed = node_item_name_recognition(state, settings=settings, output_dir=root)
        check.assertEqual(failed["item_storage_status"], "failed")
        store.assert_not_called()
    with patch("kb.import_process.node_item_name_recognition.save_item_backup", side_effect=OSError("disk full")):
        with check.assertRaises(OSError):
            node_item_name_recognition(state, settings=ItemRecognitionConfig(), output_dir=root)
    check.assertEqual(state, before)
    passed.append("存储成功与失败区分/Embedding失败禁止入库/保存失败不返回半成品状态")

    graph = build_workflow(root, split_config=SplitConfig(), item_config=ItemRecognitionConfig())
    with patch("requests.Session.post") as network:
        events = []
        with check.assertRaises(ValueError):
            for event in graph.stream({"source_path": source}, stream_mode="updates"):
                events.append(event)
        final = {key: value for event in events for update in event.values() for key, value in update.items()}
    network.assert_not_called()
    check.assertEqual([key for event in events for key in event], ["dispatch_task", "read_markdown", "node_document_split", "node_item_name_recognition"])
    check.assertIn("node_import_milvus", graph.get_graph().nodes)
    check.assertNotIn("milvus_import_status", final)
    check.assertEqual(final["markdown"], text)
    check.assertEqual(final["chunks"][0]["item_name"], source.stem)
    check.assertEqual(final["item_storage_status"], "pending_config")
    with check.assertRaisesRegex(ValueError, "切分"):
        build_workflow(root, item_config=ItemRecognitionConfig())
    pdf = root / "manual.pdf"
    pdf.write_bytes(b"%PDF-1.7 fixture")
    with patch("mineru_api.parse_remote_pdf", return_value=source):
        pdf_graph = build_workflow(root, api_url="http://mineru.example", split_config=SplitConfig(), item_config=ItemRecognitionConfig())
        pdf_events = []
        with check.assertRaises(ValueError):
            for event in pdf_graph.stream({"source_path": pdf}, stream_mode="updates"):
                pdf_events.append(event)
    check.assertEqual(pdf_events[-1]["node_item_name_recognition"]["chunks"][0]["item_name"], "manual")
    passed.append("真实LangGraph Markdown/PDF分支接入主体节点/缺配置零外部调用/自动字段合并")

for item in passed:
    print(f"PASS: {item}")
print(f"通过 {len(passed)} 组主体识别检查；Embedding与Milvus使用模拟响应。")
