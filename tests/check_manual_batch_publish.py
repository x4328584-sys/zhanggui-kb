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
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_milvus_versions import MemoryClient, active_ids, settings
from kb.milvus_versions import VersionRegistry

module = importlib.import_module("app.tool.manual_batch_publish")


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
