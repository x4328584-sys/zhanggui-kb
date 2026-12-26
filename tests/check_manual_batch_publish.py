"""批量手册发布离线验收：fake Milvus + 真实临时 SQLite，禁止外部调用。"""
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
import hashlib
import importlib
from io import StringIO
from itertools import count
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_milvus_versions import MemoryClient, active_ids, settings
from kb.milvus_versions import VersionRegistry

module = importlib.import_module("app.tool.manual_batch_publish")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "recovery"))
import catalog
import restore
import verify
from kb.import_process.node_item_name_recognition import build_item_update


def document(title, task, content="测试正文", chunks=2, key=None):
    return {"task_id": task, "item_name": "同一设备", "file_title": title,
            "source_path": str(Path(title).resolve()),
            "batch_document_key": key or hashlib.sha256(title.encode()).hexdigest(),
            "chunks": [{"chunk_id": f"{task}-chunk-{n}", "content": content,
                        "dense_vector": [1.] + [0.] * 1023, "sparse_vector": {"7": 0.5},
                        "extra": {"nested": ["保留", n]}, "parent_title": "章节"}
                       for n in range(chunks)]}


class RecoveryAssetTests(unittest.TestCase):
    def setUp(self):
        self.env = {"MINIO_ENDPOINT": "http://127.0.0.1:19000", "MILVUS_URI": "http://127.0.0.1:19531",
                    "MINERU_API_URL": "http://127.0.0.1:18000"}
        self.config = MagicMock(bucket="fixture", public_base=self.env["MINIO_ENDPOINT"] + "/fixture")
        self.enterContext(patch("utils.image_url_utils.load_image_link_config", return_value=self.config))
        self.store = self.enterContext(patch("minio.Minio")).return_value
        self.refresh = self.enterContext(patch("utils.image_url_utils.refresh_minio_image_urls"))
        self.http = self.enterContext(patch("httpx.Client"))
        self.output = self.enterContext(redirect_stdout(StringIO()))

    def test_empty_inventory_continues_to_pdf(self):
        self.store.list_objects.return_value = iter(())
        manifest = {"images": {}}
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp)
            target = private / "verified.json"
            target.write_text("{}", encoding="utf-8")
            with patch.object(sys, "argv", ["verify.py", "--pdf"]), \
                 patch.object(verify, "PRIVATE", private), \
                 patch.object(verify, "dotenv_values", return_value=self.env), \
                 patch.object(verify, "read", return_value=manifest), \
                 patch.object(verify, "check_index") as index, patch.object(verify, "check_pdf") as pdf:
                verify.main()
        index.assert_called_once_with(self.env, manifest)
        self.store.list_objects.assert_called_once_with("fixture", prefix="zhanggui-images/", recursive=True)
        self.refresh.assert_not_called()
        self.http.assert_not_called()
        self.assertIn("skip signed sample and anonymous check: no images in manifest", self.output.getvalue())
        self.assertNotIn("[OK]", self.output.getvalue())
        pdf.assert_called_once_with(self.env)

    def test_manifest_option_stays_within_private_dir(self):
        self.store.list_objects.return_value = iter(())
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            private = base / "private"
            private.mkdir()
            candidate = private / "verified.candidate.json"
            candidate.write_text('{"images": {}}', encoding="utf-8")
            outside = base / "outside.json"
            outside.write_text('{"images": {}}', encoding="utf-8")
            with patch.object(verify, "PRIVATE", private), \
                 patch.object(verify, "dotenv_values", return_value=self.env), \
                 patch.object(verify, "check_index") as index:
                for bad in (outside, private / ".." / "outside.json"):
                    with self.subTest(bad=bad.name), \
                         patch.object(sys, "argv", ["verify.py", "--manifest", str(bad)]):
                        with self.assertRaisesRegex(ValueError, "manifest outside private"):
                            verify.main()
                index.assert_not_called()
                with patch.object(sys, "argv", ["verify.py", "--manifest", str(candidate)]):
                    verify.main()
                index.assert_called_once_with(self.env, {"images": {}})
                self.assertIn("verified.candidate.json", self.output.getvalue())

    def test_empty_manifest_still_consumes_inventory(self):
        def unavailable():
            yield MagicMock(object_name="zhanggui-images/other.jpg")
            raise PermissionError()

        self.store.list_objects.return_value = unavailable()
        with self.assertRaises(PermissionError):
            verify.check_assets(self.env, {"images": {}})
        self.refresh.assert_not_called()
        self.http.assert_not_called()
        self.assertNotIn("skip", self.output.getvalue())

    def test_invalid_or_missing_images(self):
        for images in (None, []):
            with self.subTest(images=images), self.assertRaisesRegex(ValueError, "invalid images"):
                verify.check_assets(self.env, {"images": images})
        self.store.list_objects.assert_not_called()
        self.store.list_objects.return_value = []
        with self.assertRaisesRegex(ValueError, "unavailable objects"):
            verify.check_assets(self.env, {"images": {"zhanggui-images/missing.jpg": {}}})
        self.refresh.assert_not_called()
        self.http.assert_not_called()

    def test_samples_require_expected_prefix_hash_and_private_access(self):
        key = "zhanggui-images/fixture.jpg"
        original = self.config.public_base + "/" + key
        sample = self.env["MINIO_ENDPOINT"] + "/sample"
        manifest = {"images": {key: {"sha256": hashlib.sha256(b"fixture").hexdigest()}}}
        self.store.list_objects.return_value = [MagicMock(object_name=key)]
        web = self.http.return_value.__enter__.return_value
        for status in (401, 403):
            with self.subTest(status=status):
                self.refresh.return_value = [sample]
                web.get.side_effect = [MagicMock(content=b"fixture"), MagicMock(status_code=status)]
                verify.check_assets(self.env, manifest)
                self.refresh.assert_called_once_with([original], config=self.config)
                self.assertEqual(web.get.call_args_list, [call(sample), call(original)])
                self.refresh.reset_mock()
                web.get.reset_mock()
        for url, data, status, reason in [
            ("https://other.invalid/sample", b"fixture", 403, "unexpected link"),
            (sample, b"changed", 403, "invalid object"),
            (sample, b"fixture", 200, "anonymous object"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.refresh.return_value = [url]
                web.get.side_effect = [MagicMock(content=data), MagicMock(status_code=status)]
                verify.check_assets(self.env, manifest)


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = replace(settings, milvus_version_db=str(Path(self.temp.name) / "versions.sqlite3"))
        self.client = MemoryClient()
        self.client.rows = {}
        self.registry = VersionRegistry(self.config)
        self.network = patch("socket.create_connection", side_effect=AssertionError("unexpected network"))
        self.network.start()
        self.addCleanup(self.network.stop)

    def publish(self, value):
        return module.publish_preserving_documents(value, self.config, self.temp.name, client=self.client)

    def active(self):
        with self.registry.search_filter() as expr:
            return deepcopy(self.client.selected(expr))

    def backup(self, title, task):
        state = document(title, task)
        state.update(build_item_update(state, state["item_name"], [task], "llm"))
        state.update(item_dense_vector=[1.] + [0.] * 1023, item_sparse_vector={"7": .5})
        folder = Path(self.temp.name) / "outputs" / "tasks" / task
        folder.mkdir(parents=True)
        (folder / "checkpoint.json").write_text(json.dumps({"state": state}), encoding="utf8")
        result = module.publish_preserving_documents(state, self.config, folder, client=self.client)
        return result["milvus_import_result_path"]

    def recovery(self, path, *, empty_entry=False):
        root = Path(self.temp.name)
        old = {"MILVUS_URI": self.config.milvus_uri, "MILVUS_VERSION_DB": self.config.milvus_version_db,
               "MILVUS_CHUNK_COLLECTION": self.config.milvus_chunk_collection,
               "MILVUS_DATABASE": self.config.milvus_database, "MINIO_BUCKET": "fixture"}
        config = {"MINIO_PUBLIC_BASE_URL": "fixture"}
        dest = path.parent / "target"
        dest.mkdir()
        settings_out = replace(self.config, milvus_version_db=str(dest / "new.sqlite3"))
        for target, key, value in [(catalog, "ROOT", root), (restore, "ROOT", root)]:
            self.enterContext(patch.object(target, key, value))
        self.enterContext(patch.object(catalog, "dotenv_values", return_value=old))
        self.enterContext(patch("kb.import_process.item_services.load_item_config", return_value=settings_out))
        manifest = catalog.audit(report=False)
        ids = restore.preflight(old, manifest, config)
        if empty_entry:
            manifest["documents"][0] = None
        client = MemoryClient()
        client.rows = {}
        client.list_collections = lambda **kwargs: []
        client.close = lambda: None
        items = {}
        def upsert(row, *args):
            items[row["id"]] = row
        client.query = lambda *args, **kwargs: [{"id": key} for key in items]
        self.enterContext(patch("kb.import_process.item_services.upsert_item_record", side_effect=upsert))
        for name in ("httpx.Client", "pymongo.MongoClient", "minio.Minio"):
            self.enterContext(patch(name, MagicMock()))
        self.enterContext(patch("pymilvus.MilvusClient", return_value=client))
        self.enterContext(patch.object(restore, "unpack", return_value=(None, b"test")))
        (dest / "server.crt").write_bytes(b"test")
        (dest / "receipt.txt").write_text("fixture", encoding="utf8")
        from collections import defaultdict
        config = defaultdict(lambda: "fixture", config)
        return lambda: restore.publish(old, manifest, config, dest, ids), items, client, settings_out

    def test_recover_two_manuals_and_replace_only_one(self):
        self.backup("A.pdf", "task-a")
        path = self.backup("B.pdf", "task-b")
        for tasks in ({"task-a", "task-b"}, {"task-a2", "task-b"}):
            if "task-a2" in tasks:
                path = self.backup("A.pdf", "task-a2")
            recover, items, client, config = self.recovery(path)
            recover()
            registry = VersionRegistry(config)
            restored = [client.rows[k] for k in active_ids(registry, client)]
            self.assertEqual(len(restored), 4)
            self.assertEqual({r["task_id"] for r in restored}, tasks)
            self.assertEqual({r["document_id"] for r in restored}, set(items))
            self.assertEqual(len(items), 2)
            for row in restored:
                item = items[row["document_id"]]
                self.assertEqual(item["metadata"]["task_id"], row["task_id"])
                self.assertEqual(item["source_path"], row["source_path"])
                self.assertEqual(item["metadata"]["aliases"], [row["task_id"]])
                self.assertIn(row["source_chunk_id"], item["metadata"]["chunk_ids"])
                self.assertEqual(len(item["metadata"]["chunk_ids"]), 2)

            with registry.transaction() as db:
                versions = db.execute("SELECT version, backup FROM versions WHERE status='active'").fetchall()
            self.assertEqual(len(versions), 1)
            version, backup = versions[0]
            rebuilt = catalog.load_state(version, "同一设备", Path(backup))
            self.assertEqual({s["task_id"] for s in catalog.document_states(rebuilt)}, tasks)

    def test_preflight_material_must_still_match_before_writing(self):
        for case in ("alias", "retained_vector", "union", "null", "unchanged"):
            with self.subTest(case=case):
                first = self.backup("A.pdf", "task-a-" + case)
                path = self.backup("B.pdf", "task-b-" + case)
                recover, items, client, config = self.recovery(path, empty_entry=case == "null")
                if case == "unchanged":
                    recover()
                    self.assertEqual(len(items), 2)
                    self.assertEqual(len(client.rows), 4)
                    continue
                if case == "union":
                    path.write_bytes(path.read_bytes() + b" ")
                elif case != "null":
                    base = first if case == "retained_vector" else path
                    cp = base.parent.parent / "checkpoint.json"
                    payload = catalog.read(cp)
                    if case == "alias":
                        payload["state"]["item_aliases"] = ["changed"]
                    else:
                        payload["state"]["item_dense_vector"][:2] = [0., 1.]
                    cp.write_text(json.dumps(payload), encoding="utf8")
                with self.assertRaises(ValueError):
                    recover()
                self.assertFalse(items)
                self.assertFalse(client.rows)
                self.assertFalse(Path(config.milvus_version_db).exists())

    def test_refuse_mixed_document_sources(self):
        self.backup("A.pdf", "task-a")
        path = self.backup("B.pdf", "task-b")
        data = catalog.read(path)
        data["records"][-1]["source_path"] = data["records"][0]["source_path"]
        path.write_text(json.dumps(data), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "合并记录"):
            self.recovery(path)

    def test_two_documents_and_repeat_preserve_records(self):
        a, b = document("手册A.pdf", "task-a"), document("手册B.pdf", "task-b")
        before = deepcopy(a)
        first = self.publish(a)
        self.assertEqual(a, before)
        baseline = {r["source_chunk_id"]: r for r in self.active()}
        second = self.publish(b)
        self.assertEqual(second["batch_import_counts"],
                         {"retained": 2, "new": 2, "replaced": 0, "active": 4, "documents": 2})
        for row in self.active():
            if row["task_id"] != "task-a":
                continue
            old = baseline[row["source_chunk_id"]]
            for field in ("file_title", "content", "task_id", "document_id", "source_path", "dense", "sparse"):
                self.assertEqual(row[field], old[field])
            self.assertEqual({k: v for k, v in row["metadata"].items() if k != "import_version"},
                             {k: v for k, v in old["metadata"].items() if k != "import_version"})
        third = self.publish(document("手册A.pdf", "task-a-again", "更新测试正文"))
        self.assertEqual(third["batch_import_counts"],
                         {"retained": 2, "new": 2, "replaced": 2, "active": 4, "documents": 2})
        self.assertEqual({r["task_id"] for r in self.active()}, {"task-b", "task-a-again"})
        self.assertEqual(len(third["chunks"]), 2)
        self.assertTrue(all(c["task_id"] == "task-a-again" for c in third["chunks"]))
        self.assertTrue(set(first["chunk_storage_record_ids"]).issubset(self.client.rows))
        self.assertNotIn("delete", self.client.events)
        backup = json.loads(third["milvus_import_result_path"].read_text(encoding="utf-8"))
        self.assertEqual(len(backup["records"]), 4)
        self.assertEqual(len(backup["chunks"]), 4)
        self.assertEqual(backup["input_identity"]["task_id"], "task-a-again")
        self.assertEqual(backup["publication_status"], "prepared")

    def test_legacy_title_fallback_and_key_precedence(self):
        first = self.publish(document("手册A.pdf", "task-a"))
        for row in self.client.rows.values():
            row["metadata"].pop("batch_document_key", None)
        replaced = self.publish(document("手册A.pdf", "task-new"))
        self.assertEqual(replaced["batch_import_counts"]["replaced"], 2)
        distinct_key = hashlib.sha256(b"different file bytes").hexdigest()
        separate = self.publish(document("手册A.pdf", "task-different", key=distinct_key))
        self.assertEqual(separate["batch_import_counts"]["retained"], 2)
        self.assertEqual(separate["batch_import_counts"]["documents"], 2)

    def test_insert_failure_leaves_old_active(self):
        self.publish(document("手册A.pdf", "task-a"))
        before = self.active()
        self.client.fail_insert = self.client.insert_calls + 2
        with self.assertRaisesRegex(ValueError, "阶段=insert") as caught:
            self.publish(document("手册B.pdf", "task-b"))
        self.assertEqual(self.active(), before)
        self.assertNotIn("PRIVATE-SECRET", str(caught.exception))
        self.assertNotIn("delete", self.client.events)

    def test_probe_and_backup_failure_leave_old_active(self):
        self.publish(document("手册A.pdf", "task-a"))
        before = self.active()
        with patch.object(self.client, "hybrid_search", return_value=[[]]), self.assertRaises(ValueError):
            self.publish(document("手册B.pdf", "task-b"))
        self.assertEqual(self.active(), before)
        with patch.object(module, "_save_backup", side_effect=OSError("PRIVATE-SECRET")), self.assertRaises(ValueError):
            self.publish(document("手册B.pdf", "task-c"))
        self.assertEqual(self.active(), before)

    def test_full_readback_corruption_rejected(self):
        self.publish(document("手册A.pdf", "task-a"))
        before = self.active()
        original = module._verify_records
        def corrupt(client, config, prepared, chunks):
            client.rows[chunks[0]["pk"]]["document_id"] = "bad-association"
            return original(client, config, prepared, chunks)
        with patch.object(module, "_verify_records", side_effect=corrupt), self.assertRaisesRegex(ValueError, "阶段=verify"):
            self.publish(document("手册B.pdf", "task-b"))
        self.assertEqual(self.active(), before)

    def test_cas_conflict_keeps_other_publish(self):
        self.publish(document("手册A.pdf", "task-a"))
        original = VersionRegistry.publish
        winner = {}
        def competing(registry, version, backup):
            with patch.object(VersionRegistry, "publish", original):
                winner.update(self.publish(document("手册C.pdf", "task-c")))
            return original(registry, version, backup)
        with patch.object(VersionRegistry, "publish", competing), self.assertRaisesRegex(ValueError, "阶段=publish"):
            self.publish(document("手册B.pdf", "task-b"))
        self.assertEqual({r["task_id"] for r in self.active()}, {"task-a", "task-c"})
        self.assertEqual(len(self.active()), 4)

    def test_lost_publish_receipt_confirmed_as_success(self):
        original = VersionRegistry.publish
        def committed_then_lost(registry, version, backup):
            original(registry, version, backup)
            raise RuntimeError("PRIVATE-SECRET")
        with patch.object(VersionRegistry, "publish", committed_then_lost):
            result = self.publish(document("手册A.pdf", "task-a"))
        self.assertEqual(result["milvus_import_status"], "complete")
        self.assertEqual(active_ids(self.registry, self.client), set(result["chunk_storage_record_ids"]))


class BatchPdfVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.batch_root = self.root / "outputs" / "manuals_batch"
        self.batch_root.mkdir(parents=True)

    def _write_pdf(self, rel_path, content=b"%PDF-1.4\nfixture\n"):
        path = self.batch_root / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        sha = hashlib.sha256(content).hexdigest()
        key = hashlib.sha256((path.name.casefold() + "\n" + sha).encode()).hexdigest()
        return path, sha, key

    def _write_manifest(self, batch_name, entries):
        folder = self.batch_root / batch_name
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "manifest.json"
        path.write_text(json.dumps({"files": entries}, ensure_ascii=False), encoding="utf-8")
        return path

    def test_same_and_cross_batch_valid(self):
        pdf, sha, key = self._write_pdf("batch1/sources/001/manual.pdf")
        origin = {"index": 1, "filename": pdf.name, "source_path": str(pdf), "sha256": sha}
        reused = {**origin, "batch_document_key": key}
        self._write_manifest("batch1", [origin])
        self._write_manifest("batch2", [reused])
        sources, cross = catalog._verify_batch_pdfs(self.batch_root)
        self.assertEqual(sources, [sha, sha])
        self.assertEqual(cross, 1)

        origin_with_key = {**origin, "batch_document_key": key}
        self._write_manifest("batch1", [origin_with_key])
        sources, cross = catalog._verify_batch_pdfs(self.batch_root)
        self.assertEqual(sources, [sha, sha])
        self.assertEqual(cross, 1)

    def test_rejects_tampered_and_illegal_cross_batch_refs(self):
        pdf, sha, key = self._write_pdf("batch1/sources/001/manual.pdf")
        unregistered, usha, ukey = self._write_pdf("batch1/sources/002/unregistered.pdf", b"%PDF-1.4\nother\n")
        orphan, osha, okey = self._write_pdf("no_manifest/sources/001/orphan.pdf", b"%PDF-1.4\norphan\n")
        outside = self.root / "outputs" / "outside.pdf"
        outside.write_bytes(b"%PDF-1.4\noutside\n")
        outside_sha = hashlib.sha256(outside.read_bytes()).hexdigest()
        outside_key = hashlib.sha256((outside.name.casefold() + "\n" + outside_sha).encode()).hexdigest()

        base_origin = {"index": 1, "filename": pdf.name, "source_path": str(pdf), "sha256": sha,
                       "batch_document_key": key}
        base_reused = dict(base_origin)

        cases = [
            ("outside_batch_root", [base_origin],
             [{"filename": outside.name, "source_path": str(outside), "sha256": outside_sha,
               "batch_document_key": outside_key}], "超出批次目录"),
            ("traversal_outside_batch_root", [base_origin],
             [{"filename": outside.name, "source_path": str(self.batch_root / "batch2" / ".." / ".." / "outside.pdf"),
               "sha256": outside_sha, "batch_document_key": outside_key}], "超出批次目录"),
            ("missing_origin_manifest", [base_origin],
             [{"filename": orphan.name, "source_path": str(orphan), "sha256": osha,
               "batch_document_key": okey}], "缺少原批次清单"),
            ("unregistered_in_origin", [base_origin],
             [{"filename": unregistered.name, "source_path": str(unregistered), "sha256": usha,
               "batch_document_key": ukey}], "未在原批次清单登记"),
            ("sha_mismatch_with_origin", [base_origin],
             [{**base_reused, "sha256": "0" * 64}], "哈希不一致"),
            ("filename_mismatch_with_origin", [base_origin],
             [{**base_reused, "filename": "renamed.pdf"}], "文档标识不一致"),
            ("origin_key_mismatch", [{**base_origin, "batch_document_key": "1" * 64}],
             [base_reused], "文档标识不一致"),
            ("reused_key_mismatch", [base_origin],
             [{**base_reused, "batch_document_key": "2" * 64}], "文档标识不一致"),
            ("duplicate_origin_path", [base_origin, dict(base_origin)],
             [base_reused], "来源路径重复"),
            ("duplicate_cross_batch_entry", [base_origin],
             [base_reused, dict(base_reused)], "来源路径重复"),
        ]
        for label, origin_entries, reused_entries, pattern in cases:
            with self.subTest(case=label):
                self._write_manifest("batch1", origin_entries)
                self._write_manifest("batch2", reused_entries)
                with self.assertRaisesRegex(ValueError, pattern):
                    catalog._verify_batch_pdfs(self.batch_root)

        self._write_manifest("batch1", [base_origin])
        self._write_manifest("batch2", [base_reused])
        self._write_manifest("batch3", [dict(base_reused)])
        sources, cross = catalog._verify_batch_pdfs(self.batch_root)
        self.assertEqual((len(sources), cross), (3, 2))

        self._write_manifest("batch1", [])
        self._write_manifest("batch2", [base_reused])
        self._write_manifest("batch3", [dict(base_reused)])
        with self.assertRaisesRegex(ValueError, "未在原批次清单登记"):
            catalog._verify_batch_pdfs(self.batch_root)

        self._write_manifest("batch1", [base_origin])
        self._write_manifest("batch2", [base_reused])
        (self.batch_root / "batch3" / "manifest.json").unlink()
        pdf.write_bytes(b"%PDF-1.4\ntampered\n")
        with self.assertRaisesRegex(ValueError, "哈希错误"):
            catalog._verify_batch_pdfs(self.batch_root)

    def test_verify_batch_edge_cases(self):
        missing = self.root / "does_not_exist"
        self.assertEqual(catalog._verify_batch_pdfs(missing), ([], 0))

        top_pdf = self.batch_root / "top.pdf"
        top_pdf.write_bytes(b"%PDF-1.4\ntop\n")
        top_sha = hashlib.sha256(top_pdf.read_bytes()).hexdigest()
        top_key = hashlib.sha256((top_pdf.name.casefold() + "\n" + top_sha).encode()).hexdigest()
        self._write_manifest("batch1", [{"filename": top_pdf.name, "source_path": str(top_pdf),
                                         "sha256": top_sha, "batch_document_key": top_key}])
        with self.assertRaisesRegex(ValueError, "缺少原批次目录"):
            catalog._verify_batch_pdfs(self.batch_root)

        bad_cases = [
            ("files_not_list", {"files": {}}, "文件列表无效"),
            ("missing_source_path", {"files": [{"sha256": top_sha}]}, "条目无效"),
            ("missing_sha256", {"files": [{"source_path": str(top_pdf)}]}, "缺少哈希"),
        ]
        for label, payload, pattern in bad_cases:
            with self.subTest(case=label):
                (self.batch_root / "batch1" / "manifest.json").write_text(
                    json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, pattern):
                    catalog._verify_batch_pdfs(self.batch_root)

    def test_conflicting_image_hashes_within_one_task(self):
        folder = self.root / "task"
        folder.mkdir()
        key = f"zhanggui-images/{'a'*24}/{'b'*32}/{'c'*64}.jpg"
        first = {"object_name": key, "sha256": "c" * 64}
        other = {**first, "sha256": "d" * 64}

        def save(name, results):
            (folder / name).write_text(json.dumps({
                "bucket": "fixture", "status": "completed", "results": results,
            }), encoding="utf-8")

        for pair in ([first, other], [other, first]):
            save("a.images.json", pair)
            with self.assertRaisesRegex(ValueError, "同名图片哈希冲突"):
                catalog.collect_images(folder, "fixture")
        save("a.images.json", [first, first])
        save("b.images.json", [first])
        self.assertEqual(catalog.collect_images(folder, "fixture"), {key: first["sha256"]})
        save("b.images.json", [other])
        with self.assertRaisesRegex(ValueError, "同名图片哈希冲突"):
            catalog.collect_images(folder, "fixture")
        with self.assertRaisesRegex(ValueError, "同名图片哈希冲突"):
            catalog._index_output_images(self.root, "fixture")

    def test_slow_scans_report_progress_before_completion(self):
        pdf, sha, _ = self._write_pdf("batch1/sources/sample.pdf")
        self._write_manifest("batch1", [{"source_path": str(pdf), "sha256": sha}])
        (self.root / "sample.images.json").write_text(json.dumps({
            "bucket": "fixture", "status": "completed", "results": [],
        }), encoding="utf-8")
        messages = StringIO()
        with patch.object(catalog, "time") as clock, redirect_stdout(messages):
            clock.monotonic.side_effect = count(0, 11)
            catalog._index_output_images(self.root, "fixture")
            catalog._verify_batch_pdfs(self.batch_root)
        log = messages.getvalue()
        self.assertLess(log.index("扫描图片清单目录"), log.index("索引原始图片清单"))
        self.assertLess(log.index("加载批次清单"), log.index("手册 PDF 核对完成"))
        self.assertIn("已核对手册 PDF", log)
        self.assertNotIn(str(pdf), log)

    def test_image_url_boundary_in_audit_and_restore(self):
        key = f"zhanggui-images/{'a'*24}/{'b'*32}/{'c'*64}.jpg"
        url = "https://old.invalid/zhanggui-images/" + key
        base = "https://new.invalid/zhanggui-images"
        for tail in (".bak", "/other", "x", "%2Fother", ".bak?a=b", "/other?a=b"):
            with self.subTest(tail=tail):
                state = {"chunks": [{"content": f"![]({url}{tail})"}]}
                with self.assertRaisesRegex(ValueError, "无法识别的图片地址"):
                    catalog._extract_image_keys(state)
                with self.assertRaises(ValueError):
                    restore.rewrite(deepcopy(state), {key: {}}, base)
        for template in ("{}", "![]({})", "<{}>", '"{}"', "{} 次"):
            with self.subTest(template=template):
                content = template.format(url + "?a=b&c=d")
                state = {"chunks": [{"content": content}]}
                self.assertEqual(catalog._extract_image_keys(state), {key})
                self.assertEqual(restore.rewrite(state, {key: {}}, base), {key})
                self.assertEqual(state["chunks"][0]["content"], template.format(base + "/" + key))

    def test_manifest_lock_excludes_another_process_until_replace(self):
        target = self.root / "verified.json"
        catalog._write_manifest_atomic({"v": 0}, target)
        contender = """import sys
from pathlib import Path
import catalog
try:
    catalog._write_manifest_atomic({"v": 2}, Path(sys.argv[1]))
except BlockingIOError:
    sys.exit(17)
"""
        replace_file = catalog.os.replace

        def replace_while_contended(src, dst):
            result = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", "-c", contender, str(target)],
                cwd=Path(catalog.__file__).parent, capture_output=True, timeout=15,
            )
            self.assertEqual(result.returncode, 17)
            self.assertEqual(catalog.read(target), {"v": 0})
            replace_file(src, dst)

        with patch.object(catalog.os, "replace", side_effect=replace_while_contended):
            catalog._write_manifest_atomic({"v": 1}, target)
        self.assertEqual(catalog.read(target), {"v": 1})
        catalog._write_manifest_atomic({"v": 2}, target)
        self.assertEqual(catalog.read(target), {"v": 2})
        self.assertEqual(sorted(catalog.read(p)["v"] for p in self.root.glob("verified.before-*.json")), [0, 1])
        self.assertFalse(list(self.root.glob("*.part")))

    def test_manifest_replace_failure_preserves_original_and_releases_lock(self):
        target = self.root / "verified.json"
        previous = b'{"v": 0}'
        target.write_bytes(previous)
        with patch.object(catalog.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            catalog._write_manifest_atomic({"v": 1}, target)
        self.assertEqual(target.read_bytes(), previous)
        self.assertFalse(list(self.root.glob("*.part")))
        catalog._write_manifest_atomic({"v": 2}, target)
        self.assertEqual(catalog.read(target), {"v": 2})

    def test_locked_file_cannot_be_a_manifest_target(self):
        target = self.root / "verified.json"
        with catalog._manifest_lock(target):
            with self.assertRaisesRegex(ValueError, "JSON 文件"):
                catalog._write_manifest_atomic({"v": 2}, self.root / "verified.json.lock")
            with self.assertRaises(BlockingIOError):
                catalog._write_manifest_atomic({"v": 3}, target)
        self.assertFalse(target.exists())

    def test_verified_candidate_and_backup_round_trip(self):
        target = self.root / "verified.json"
        candidate = self.root / "verified.candidate.json"
        catalog._write_manifest_atomic({"v": 0}, target)
        original_sha = catalog.digest(target)
        catalog._write_manifest_atomic({"v": 1}, candidate)
        approved_sha = catalog.digest(candidate)
        approved, _ = catalog._verified_json(candidate, expected=approved_sha)
        catalog._write_manifest_atomic(approved, target)
        self.assertEqual(catalog.read(target), {"v": 1})
        backup, = self.root.glob("verified.before-*.json")
        original, _ = catalog._verified_json(backup, expected=original_sha)
        self.assertEqual(original, {"v": 0})
        catalog._write_manifest_atomic(original, target)
        self.assertEqual(catalog.read(target), {"v": 0})
        candidate.write_text('{"v": 2}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "恢复材料已变更"):
            catalog._verified_json(candidate, expected=approved_sha)

    def test_unchanged_windows_manifest_keeps_original_bytes(self):
        target = self.root / "verified.json"
        original = b'{\r\n  "v": 1\r\n}'
        target.write_bytes(original)
        with patch.object(catalog.os, "replace") as replace_file:
            catalog._write_manifest_atomic({"v": 1}, target)
        replace_file.assert_not_called()
        self.assertEqual(target.read_bytes(), original)
        self.assertFalse(list(self.root.glob("verified.before-*.json")))

    def test_direct_inventory_only_includes_referenced_images(self):
        folder = self.root / "outputs" / "task"
        folder.mkdir()
        entries = []
        for name in ("used", "spare"):
            data = name.encode()
            sha = hashlib.sha256(data).hexdigest()
            key = f"zhanggui-images/{'a'*24}/{'b'*32}/{sha}.jpg"
            (folder / (name + ".jpg")).write_bytes(data)
            entries.append({"object_name": key, "sha256": sha})
        inventory = folder / "task.images.json"
        inventory.write_text(json.dumps({
            "bucket": "fixture", "status": "completed", "results": entries,
        }), encoding="utf-8")
        used, spare = (row["object_name"] for row in entries)
        state = document("manual.pdf", "task", f"![](https://old.invalid/zhanggui-images/{used})")
        state.update(build_item_update(state, state["item_name"], ["task"], "llm"))
        state.update(item_dense_vector=[1.] + [0.] * 1023, item_sparse_vector={"7": .5},
                     milvus_import_version="v1")
        for chunk in state["chunks"]:
            chunk["import_version"] = "v1"
        backup = folder / "published" / "chunks.json"
        backup.parent.mkdir()
        backup.write_text(json.dumps(state), encoding="utf-8")
        rows = [("v1", "同一设备", backup)]
        config = {"MINIO_PUBLIC_BASE_URL": "https://new.invalid/zhanggui-images"}
        with patch.object(catalog, "ROOT", self.root), \
             patch.object(catalog, "dotenv_values", return_value={"MINIO_BUCKET": "fixture"}), \
             patch.object(catalog, "snapshot", return_value=rows), \
             patch.object(restore, "snapshot", return_value=rows), \
             patch("kb.import_process.item_services.load_item_config", return_value=settings):
            manifest = catalog.audit(report=False)
            self.assertEqual(set(manifest["images"]), {used})
            self.assertEqual(restore.preflight({}, manifest, config), {state["item_document_id"]})
            manifest["images"][spare] = {"sha256": entries[1]["sha256"]}
            with self.assertRaisesRegex(ValueError, "正文未引用"):
                restore.preflight({}, manifest, config)
            del manifest["images"][spare]
            manifest["images"][used]["sha256"] = entries[1]["sha256"]
            with self.assertRaisesRegex(ValueError, "对象键与哈希不符"):
                restore.preflight({}, manifest, config)
            for chunk in state["chunks"]:
                chunk["content"] = "无图"
            backup.write_text(json.dumps(state), encoding="utf-8")
            empty = catalog.audit(report=False)
            self.assertEqual(empty["images"], {})
            self.assertEqual(restore.preflight({}, empty, config), {state["item_document_id"]})

    def test_audit_output_path_and_rebuilt_image_fallback(self):
        pdf, sha, key = self._write_pdf("batch1/sources/001/manual.pdf")
        origin = {"index": 1, "filename": pdf.name, "source_path": str(pdf), "sha256": sha}
        reused = {**origin, "batch_document_key": key}
        self._write_manifest("batch1", [origin])
        self._write_manifest("batch2", [reused])

        orig_task = self.root / "outputs" / "tasks" / "orig-task"
        img_dir = orig_task / "images"
        img_dir.mkdir(parents=True)
        img_bytes = b"synthetic-image"
        img_sha = hashlib.sha256(img_bytes).hexdigest()
        (img_dir / "sample.jpg").write_bytes(img_bytes)
        obj_key = f"zhanggui-images/{'a'*24}/{'b'*32}/{img_sha}.jpg"
        spare = b"not-referenced"
        spare_sha = hashlib.sha256(spare).hexdigest()
        spare_key = f"zhanggui-images/{'a'*24}/{'b'*32}/{spare_sha}.jpg"
        (img_dir / "spare.jpg").write_bytes(spare)
        (img_dir / "sample.images.json").write_text(json.dumps({
            "bucket": "fixture", "status": "completed",
            "results": [{"object_name": obj_key, "sha256": img_sha},
                        {"object_name": spare_key, "sha256": spare_sha}],
        }), encoding="utf-8")

        rebuilt_dir = self.root / "outputs" / "rebuilt" / "ins-test" / "milvus_import_1"
        rebuilt_dir.mkdir(parents=True)
        state = document("manual.pdf", "orig-task",
                         content=f"![](http://127.0.0.1:19000/zhanggui-images/{obj_key})")
        state.update(build_item_update(state, state["item_name"], ["orig-task"], "llm"))
        state.update(item_dense_vector=[1.] + [0.] * 1023, item_sparse_vector={"7": .5},
                     milvus_import_version="v1")
        for chunk in state["chunks"]:
            chunk["import_version"] = "v1"
        backup = rebuilt_dir / "chunks.json"
        backup.write_text(json.dumps(state), encoding="utf-8")

        private = self.root / "private"
        private.mkdir()
        existing = private / "verified.json"
        existing.write_text('{"old": true}', encoding="utf-8")
        candidate = private / "sub" / "verified.candidate.json"
        outside = self.root / "escape" / "out.json"
        env = {"MILVUS_URI": "http://127.0.0.1:19531", "MILVUS_DATABASE": "default",
               "MILVUS_CHUNK_COLLECTION": "c", "MILVUS_VERSION_DB": str(self.root / "v.sqlite3"),
               "MINIO_BUCKET": "fixture"}
        with patch.object(catalog, "ROOT", self.root), \
             patch.object(catalog, "PRIVATE", private), \
             patch.object(catalog, "dotenv_values", return_value=env), \
             patch.object(catalog, "snapshot", return_value=[("v1", "同一设备", backup)]), \
             patch("kb.import_process.item_services.load_item_config", return_value=settings):
            with self.assertRaisesRegex(ValueError, "超出私有恢复目录"):
                catalog.audit(report=True, output_path=outside)
            self.assertFalse(outside.exists())
            manifest = catalog.audit(report=True, output_path=candidate)
            self.assertEqual(manifest["counts"]["objects"], 1)
            self.assertEqual(manifest["counts"]["cross_batch_pdfs"], 1)
            self.assertIn(obj_key, manifest["images"])
            self.assertNotIn(spare_key, manifest["images"])
            self.assertEqual((img_dir / "spare.jpg").read_bytes(), spare)
            self.assertEqual(json.loads(existing.read_text(encoding="utf-8")), {"old": True})
            self.assertTrue(candidate.is_file())
            self.assertEqual(list(candidate.parent.glob("*.part")), [])

            # 默认路径覆盖前自动备份旧清单，内容相同时不重复备份。
            catalog.audit(report=True)
            backups = list(private.glob("verified.before-*.json"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), {"old": True})
            self.assertEqual(json.loads(existing.read_text(encoding="utf-8"))["counts"]["objects"], 1)
            catalog.audit(report=True)
            self.assertEqual(len(list(private.glob("verified.before-*.json"))), 1)
            self.assertEqual(list(private.glob("*.part")), [])

            # 重建目录内的图片清单不能作为回溯来源。
            other_rebuilt = self.root / "outputs" / "rebuilt" / "other-ins"
            other_rebuilt.mkdir(parents=True)
            moved = other_rebuilt / "sample.images.json"
            (img_dir / "sample.images.json").replace(moved)
            self.assertEqual(catalog._index_output_images(self.root / "outputs", "fixture"), {})
            with self.assertRaisesRegex(ValueError, "缺少引用图片的原始清单"):
                catalog.audit(report=False)
            moved.replace(img_dir / "sample.images.json")

            # 正文中存在无法识别的图片地址时拒绝。
            broken = json.loads(backup.read_text(encoding="utf-8"))
            broken["chunks"][0]["content"] += " http://h/zhanggui-images/zhanggui-images/BAD.JPG"
            backup.write_text(json.dumps(broken), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "无法识别的图片地址"):
                catalog._extract_image_keys(broken)
            backup.write_text(json.dumps(state), encoding="utf-8")

            (img_dir / "sample.images.json").unlink()
            with self.assertRaisesRegex(ValueError, "缺少引用图片的原始清单"):
                catalog.audit(report=False)

    def test_same_version_multi_folder_hash_conflict_and_same_second_backup(self):
        private = self.root / "private_atomic"
        target = private / "verified.json"
        with patch.object(catalog.time, "strftime", return_value="20261226-120000"):
            catalog._write_manifest_atomic({"v": 1}, target)
            catalog._write_manifest_atomic({"v": 2}, target)
            catalog._write_manifest_atomic({"v": 3}, target)
        backups = sorted(private.glob("verified.before-20261226-120000-*.json"))
        self.assertEqual(len(backups), 2)
        self.assertEqual(sorted(json.loads(p.read_text(encoding="utf-8"))["v"] for p in backups), [1, 2])
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"v": 3})
        self.assertEqual(list(private.glob("*.part")), [])

        t1 = self.root / "outputs" / "tasks" / "t1"
        t2 = self.root / "outputs" / "tasks" / "t2"
        t1.mkdir(parents=True)
        t2.mkdir(parents=True)
        dup_key = f"zhanggui-images/{'a'*24}/{'b'*32}/{'c'*64}.jpg"
        (t1 / "a.images.json").write_text(json.dumps({
            "bucket": "fixture", "status": "completed",
            "results": [{"object_name": dup_key, "sha256": "1" * 64}],
        }), encoding="utf-8")
        (t2 / "b.images.json").write_text(json.dumps({
            "bucket": "fixture", "status": "completed",
            "results": [{"object_name": dup_key, "sha256": "2" * 64}],
        }), encoding="utf-8")
        state = document("manual.pdf", "t1")
        state.update(build_item_update(state, state["item_name"], ["t1"], "llm"))
        state.update(item_dense_vector=[1.] + [0.] * 1023, item_sparse_vector={"7": .5})
        dummy_backup = t1 / "union.json"
        dummy_backup.write_text("{}", encoding="utf-8")
        env = {"MILVUS_URI": "http://127.0.0.1:19531", "MILVUS_DATABASE": "default",
               "MILVUS_CHUNK_COLLECTION": "c", "MILVUS_VERSION_DB": str(self.root / "v.sqlite3"),
               "MINIO_BUCKET": "fixture"}
        def fake_load(version, name, path, *, metadata=None, expected=None):
            metadata.update(sha256="x", checkpoints={
                str((t1 / "checkpoint.json").relative_to(self.root)): "h1",
                str((t2 / "checkpoint.json").relative_to(self.root)): "h2",
            })
            return state
        with patch.object(catalog, "ROOT", self.root), \
             patch.object(catalog, "dotenv_values", return_value=env), \
             patch.object(catalog, "snapshot", return_value=[("v1", "同一设备", dummy_backup)]), \
             patch.object(catalog, "load_state", side_effect=fake_load), \
             patch("kb.import_process.item_services.load_item_config", return_value=settings):
            with self.assertRaisesRegex(ValueError, "同名图片哈希冲突"):
                catalog.audit(report=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
