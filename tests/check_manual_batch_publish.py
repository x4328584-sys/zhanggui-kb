"""批量手册发布离线验收：fake Milvus + 真实临时 SQLite，禁止外部调用。"""
from copy import deepcopy
from dataclasses import replace
import hashlib
import importlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_milvus_versions import MemoryClient, active_ids, settings
from kb.milvus_versions import VersionRegistry

module = importlib.import_module("app.tool.manual_batch_publish")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "recovery"))
import catalog
import restore
from kb.import_process.node_item_name_recognition import build_item_update


def document(title, task, content="测试正文", chunks=2, key=None):
    return {"task_id": task, "item_name": "同一设备", "file_title": title,
            "source_path": str(Path(title).resolve()),
            "batch_document_key": key or hashlib.sha256(title.encode()).hexdigest(),
            "chunks": [{"chunk_id": f"{task}-chunk-{n}", "content": content,
                        "dense_vector": [1.] + [0.] * 1023, "sparse_vector": {"7": 0.5},
                        "extra": {"nested": ["保留", n]}, "parent_title": "章节"}
                       for n in range(chunks)]}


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
