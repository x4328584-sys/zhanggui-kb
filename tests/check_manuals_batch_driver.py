"""离线验证批次驱动的检查点、校验门槛、发布状态和失败重试。"""
from contextlib import ExitStack, nullcontext
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.tool import import_manuals_batch as driver
from app.tool import manual_batch_publish as publisher
from kb.import_process.node_item_name_recognition import save_item_backup

PRIVATE = "PRIVATE_PAYLOAD_DO_NOT_LOG"
ITEM_STAGE = "node_item_name_recognition"


class Fixture:
    def __init__(self, root: Path, count: int = 1):
        self.path = root / "manifest.json"
        self.calls = []
        self.fail_stage = None
        self.invalid_vectors = False
        self.image_warnings = []
        self.rows = []
        for index in range(1, count + 1):
            source = root / f"manual_{index}.pdf"
            source.write_bytes(b"%PDF-offline-fixture")
            self.rows.append({"index": index, "filename": source.name,
                              "source_path": str(source), "sha256": sha256(source.read_bytes()).hexdigest(),
                              "status": "pending"})
        self.manifest = {"files": self.rows, "status": "pending"}
        driver.save_json(self.path, self.manifest)
        self.image_config = SimpleNamespace(minio_bucket="offline-fixture")
        self.item_config = SimpleNamespace()
        self.client = SimpleNamespace(fput_object=lambda *a, **k: self.record("archive_source"))
        self.logs = Mock()

    def record(self, stage, state=None, update=None):
        self.calls.append(stage)
        if stage == self.fail_stage:
            if state is not None:
                state["uncommitted_mutation"] = PRIVATE
            raise RuntimeError(PRIVATE)
        return deepcopy(update or {})

    def patches(self, stack):
        stack.enter_context(patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")))
        stack.enter_context(patch.object(socket, "create_connection", side_effect=AssertionError("network forbidden")))
        stack.enter_context(patch.dict(os.environ, {"MINERU_API_URL": "https://offline.invalid/parse"}))
        stack.enter_context(patch.object(driver, "load_dotenv"))
        stack.enter_context(patch.object(driver, "configure_logging"))
        stack.enter_context(patch.object(driver, "logger", self.logs))
        stack.enter_context(patch.object(driver, "load_image_config", return_value=self.image_config))
        stack.enter_context(patch.object(driver, "load_item_config", return_value=self.item_config))
        stack.enter_context(patch.object(driver, "missing_item_settings", return_value=[]))
        stack.enter_context(patch.object(driver.milvus_client, "close"))
        stack.enter_context(patch.object(driver, "_sdk_operation", side_effect=lambda *a, **k: nullcontext()))
        stack.enter_context(patch.object(driver, "create_minio_client", return_value=self.client))
        stack.enter_context(patch.object(driver, "get_shared_image_limiter", return_value=None))
        stack.enter_context(patch.object(driver, "dispatch_task", side_effect=lambda state: self.record(
            "dispatch_task", state, {"file_title": "offline manual", "file_type": "pdf"})))
        stack.enter_context(patch.object(driver, "parse_pdf", side_effect=lambda state, *a, **k: self.record(
            "parse_pdf", state, {"markdown_content": PRIVATE})))
        stack.enter_context(patch.object(driver, "process_images", side_effect=lambda state, **k: self.record(
            "process_images", state, {"image_results": [], "image_warnings": self.image_warnings})))
        stack.enter_context(patch.object(driver, "node_document_split", side_effect=lambda state, **k: self.record(
            "node_document_split", state, {"chunks": [{"chunk_id": "source-1", "content": PRIVATE}]})))
        stack.enter_context(patch.object(driver, "node_item_name_recognition", side_effect=self.recognize))

    def recognize(self, state, **kwargs):
        chunks = deepcopy(state["chunks"])
        for chunk in chunks:
            chunk.update(dense_vector=[1.0, 0.0], sparse_vector={7: 1.0})
        return self.record("node_item_name_recognition", state, {
            "chunks": chunks, "item_name": "offline-product", "item_recognition_source": "llm",
            "item_storage_status": "stored", "chunk_embedding_status": "failed" if self.invalid_vectors else "complete",
            "chunk_embedding_failed_ids": ["source-1"] if self.invalid_vectors else [], "item_missing_settings": []})

    def save_partial(self, state, directory):
        chunks = deepcopy(state["chunks"])
        chunks[0].update(dense_vector=[1.0, 0.0], sparse_vector={"7": 1.0})
        partial = dict(chunks=chunks, task_id=state["task_id"], item_name="offline-product",
                       item_recognition_source="llm", item_storage_status="stored", item_missing_settings=[],
                       chunk_embedding_status="partial", chunk_embedding_failed_ids=[chunks[1]["chunk_id"]],
                       chunk_embedding_stats=dict(total=2, succeeded=1, failed=1, max_tokens=2048))
        path = save_item_backup(partial, state, directory)
        return {**partial, "item_result_path": path, "chunk_json_path": path}

    def prepare(self):
        return driver.prepare_document(self.rows[0], self.manifest, self.path, self.image_config, self.item_config)

    def checkpoint(self):
        return json.loads((self.path.parent / "tasks" / "001" / "checkpoint.json").read_text(encoding="utf8"))

    def run(self, *args):
        with patch.object(sys, "argv", ["import_manuals_batch", str(self.path), *args]):
            return driver.main()

    def read_manifest(self):
        return json.loads(self.path.read_text(encoding="utf8"))


class DriverChecks(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="manuals-batch-offline-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)

    def fixture(self, count=1):
        value = Fixture(self.root, count)
        value.patches(self.stack)
        return value

    def vector_fixture(self):
        f = self.fixture()
        chunks = [{"chunk_id": "source-1", "content": "ordinary"},
                  {"chunk_id": "source-2", "content": "<table>offline fixture</table>"}]
        self.stack.enter_context(patch.object(driver, "node_document_split", side_effect=lambda state, **kw:
            f.record("node_document_split", state, {"chunks": chunks})))
        return f

    def seed_failed_vector_stage(self, f):
        f.fail_stage = ITEM_STAGE
        self.assertFalse(f.run())
        f.fail_stage = None
        self.assertEqual(f.read_manifest()["files"][0]["stage"], ITEM_STAGE)
        self.assertEqual(f.checkpoint()["completed_stages"][-1], "node_document_split")
        f.calls.clear()

    def mock_committed_repair(self, f):
        def commit(manifest_path, index, settings):
            self.assertEqual((manifest_path, index, settings), (f.path, 1, f.item_config))
            row = f.read_manifest()["files"][0]
            self.assertEqual((row["status"], row["stage"]), ("failed", ITEM_STAGE))
            directory = f.path.parent / "tasks" / "001"
            backup, = directory.glob("items_*/chunks.json")
            state = json.loads(backup.read_text(encoding="utf8"))
            self.assertEqual(state["chunk_embedding_status"], "partial")
            repaired = state["chunks"][1]
            repaired.update(chunk_id="repaired-child", dense_vector=[0.0, 1.0], sparse_vector={"3": 1.0})
            state.update(chunk_embedding_status="complete", chunk_embedding_failed_ids=[])
            payload = f.checkpoint()
            payload["completed_stages"].append(ITEM_STAGE)
            payload["state"].update(state)
            driver.save_json(directory / "checkpoint.json", payload)
            return {"status": "complete"}
        return self.stack.enter_context(patch.object(driver, "repair_batch_vectors", side_effect=commit))

    def assert_publishes_repaired_checkpoint(self, f, *args):
        publish = self.stack.enter_context(patch.object(publisher, "publish_preserving_documents", return_value={
            "milvus_import_status": "complete", "milvus_import_version": "repaired-v1"}))
        self.assertTrue(f.run(*args))
        publish.assert_called_once()
        state, _, _ = publish.call_args.args
        self.assertEqual([chunk["chunk_id"] for chunk in state["chunks"]], ["source-1", "repaired-child"])
        self.assertTrue(all(chunk["batch_document_key"] == state["batch_document_key"] for chunk in state["chunks"]))
        self.assertEqual(f.read_manifest()["files"][0]["import_version"], "repaired-v1")

    def test_complete_backup_survives_checkpoint_failure_and_publishes_once(self):
        from app.tool import repair_manual_batch_vectors as repair
        from kb.import_process.item_services import ItemRecognitionConfig
        from kb.import_process.node_document_split import node_document_split

        f = self.fixture()
        f.item_config = ItemRecognitionConfig(embedding_backend="bge_m3", embedding_dimension=1024,
                                              milvus_uri="http://offline.invalid", bge_chunk_max_length=2048)
        self.stack.enter_context(patch.object(driver, "load_item_config", return_value=f.item_config))
        self.stack.enter_context(patch.object(driver, "parse_pdf", return_value={"markdown": "# 安装\n\n合成测试\n"}))
        self.stack.enter_context(patch.object(driver, "node_document_split", side_effect=node_document_split))

        def recognize(state, **kwargs):
            result = repair.build_item_update(state, "合成商品", [], "llm")
            dense, sparse = [1.] + [0.] * 1023, {"7": 0.5}
            for chunk in result["chunks"]:
                chunk.update(dense_vector=dense, sparse_vector=sparse)
            count = len(result["chunks"])
            result.update(item_dense_vector=dense, item_sparse_vector=sparse, item_storage_status="stored",
                          item_missing_settings=[], chunk_embedding_status="complete", chunk_embedding_failed_ids=[],
                          chunk_embedding_stats=dict(total=count, succeeded=count, failed=0, max_tokens=2048))
            backup = save_item_backup(result, state, kwargs["output_dir"])
            return {**result, "item_result_path": backup, "chunk_json_path": backup}

        save = driver.save_json
        def lose_checkpoint(path, data):
            if path.name == "checkpoint.json" and ITEM_STAGE in data["completed_stages"]:
                raise OSError("synthetic checkpoint failure")
            save(path, data)

        recognition = self.stack.enter_context(patch.object(driver, ITEM_STAGE, side_effect=recognize))
        publish = self.stack.enter_context(patch.object(publisher, "publish_preserving_documents",
                                                       return_value={"milvus_import_status": "complete"}))
        encode = self.stack.enter_context(patch.object(repair, "vectorize_document_chunks"))
        sync = self.stack.enter_context(patch.object(repair, "upsert_item_record"))
        with patch.object(driver, "save_json", side_effect=lose_checkpoint):
            self.assertFalse(f.run())
        directory = self.root / "tasks" / "001"
        checkpoint = directory / "checkpoint.json"
        before = checkpoint.read_bytes()
        backup, = directory.glob("items_*/chunks.json")
        original = json.loads(backup.read_bytes())
        self.assertEqual(f.checkpoint()["completed_stages"][-1], "node_document_split")
        for corrupt in (lambda b: b.update(task_id="foreign"),
                        lambda b: b.update(item_storage_status="failed"),
                        lambda b: b.update(previous_chunk_json_path="another-task"),
                        lambda b: b.update(statistics={"total": 0}),
                        lambda b: b["chunks"][0].update(source_chunk_id="foreign"),
                        lambda b: b["chunks"][0].update(content="altered"),
                        lambda b: b["chunks"][0].update(dense_vector=[1.]),
                        lambda b: b["chunks"][0].update(sparse_vector={}),
                        lambda b: b.update(item_dense_vector=[]),
                        lambda b: b["chunk_embedding_stats"].update(succeeded=0),
                        lambda b: b.update(chunk_embedding_failed_ids=["bad"])):
            broken = deepcopy(original)
            corrupt(broken)
            save(backup, broken)
            self.assertFalse(f.run("--retry-failed"))
            self.assertEqual(checkpoint.read_bytes(), before)
            publish.assert_not_called()
        save(backup, {**original, "image_results": [{"untrusted": True}]})
        self.assertTrue(f.run("--retry-failed"))
        self.assertTrue(f.run("--retry-failed"))
        recognition.assert_called_once()
        encode.assert_not_called()
        sync.assert_not_called()
        publish.assert_called_once()
        restored = publish.call_args.args[0]
        self.assertEqual(restored["image_results"], [])
        self.assertEqual(restored["chunks"][0]["chunk_id"], original["chunks"][0]["chunk_id"])
        for field in ("item_result_path", "chunk_json_path"):
            self.assertEqual(Path(restored[field]), backup)
        self.assertEqual(f.checkpoint()["completed_stages"].count(ITEM_STAGE), 1)
        self.assertEqual(f.read_manifest()["files"][0]["status"], "completed")

    def test_first_partial_repairs_immediately_and_publishes_from_checkpoint(self):
        f = self.vector_fixture()
        recognize = self.stack.enter_context(patch.object(driver, ITEM_STAGE, side_effect=lambda state, **kwargs:
            f.save_partial(state, kwargs["output_dir"])))
        repair = self.mock_committed_repair(f)
        self.assert_publishes_repaired_checkpoint(f)
        recognize.assert_called_once()
        repair.assert_called_once()

    def test_retry_failed_reuses_item_backup_and_publishes_from_checkpoint(self):
        f = self.vector_fixture()
        self.seed_failed_vector_stage(f)
        f.save_partial(f.checkpoint()["state"], self.root / "tasks" / "001")
        repair = self.mock_committed_repair(f)
        self.assert_publishes_repaired_checkpoint(f, "--retry-failed")
        repair.assert_called_once()
        self.assertEqual(f.calls, [])

    def test_retry_failed_without_item_backup_never_repeats_recognition(self):
        f = self.vector_fixture()
        self.seed_failed_vector_stage(f)
        directory = self.root / "tasks" / "001"
        driver.save_json(directory / "split_fixture" / "chunks.json", {"chunks": []})
        publish = self.stack.enter_context(patch.object(publisher, "publish_preserving_documents"))
        repair = self.stack.enter_context(patch.object(driver, "repair_batch_vectors"))
        self.assertFalse(f.run("--retry-failed"))
        self.assertEqual(f.calls, [])
        repair.assert_not_called()
        publish.assert_not_called()
        self.assertEqual(f.read_manifest()["files"][0]["status"], "failed")
        self.assertEqual(f.checkpoint()["completed_stages"][-1], "node_document_split")

    def test_failed_repair_keeps_split_checkpoint_without_publishing_or_repeating_recognition(self):
        f = self.vector_fixture()
        self.seed_failed_vector_stage(f)
        directory = self.root / "tasks" / "001"
        f.save_partial(f.checkpoint()["state"], directory)
        checkpoint = (directory / "checkpoint.json").read_bytes()
        repair = self.stack.enter_context(patch.object(driver, "repair_batch_vectors", side_effect=RuntimeError(PRIVATE)))
        publish = self.stack.enter_context(patch.object(publisher, "publish_preserving_documents"))
        self.assertFalse(f.run("--retry-failed"))
        repair.assert_called_once_with(f.path, 1, f.item_config)
        publish.assert_not_called()
        self.assertEqual(f.calls, [])
        self.assertEqual((directory / "checkpoint.json").read_bytes(), checkpoint)
        self.assertEqual(f.read_manifest()["files"][0]["status"], "failed")
        self.assertNotIn(PRIVATE, str(f.logs.mock_calls))

    def test_atomic_json_rejects_invalid_numeric_without_replacing_previous(self):
        path = self.root / "state.json"
        driver.save_json(path, {"version": "valid"})
        with self.assertRaises(ValueError):
            driver.save_json(path, {"value": float("nan")})
        self.assertEqual(json.loads(path.read_text()), {"version": "valid"})

    def test_stage_checkpoint_resume_preserves_success_and_discards_failed_mutation(self):
        f = self.fixture()
        f.fail_stage = "parse_pdf"
        with self.assertRaises(RuntimeError):
            f.prepare()
        checkpoint = f.checkpoint()
        self.assertEqual(checkpoint["completed_stages"], ["dispatch_task", "archive_source"])
        self.assertNotIn("uncommitted_mutation", checkpoint["state"])
        self.assertEqual(f.rows[0]["stage"], "parse_pdf")
        task_id = checkpoint["state"]["task_id"]
        f.calls.clear()
        f.fail_stage = None
        state, directory = f.prepare()
        self.assertEqual(f.calls, ["parse_pdf", "process_images", "node_document_split", "node_item_name_recognition"])
        self.assertEqual(state["task_id"], task_id)
        self.assertEqual(f.rows[0]["status"], "prepared")
        self.assertEqual(state["chunks"][0]["batch_document_key"], state["batch_document_key"])
        self.assertEqual(state["chunks"][0]["source_file_sha256"], f.rows[0]["sha256"])
        f.calls.clear()
        repeated, _ = f.prepare()
        self.assertEqual(f.calls, [])
        self.assertEqual(repeated["batch_document_key"], state["batch_document_key"])
        self.assertNotIn(PRIVATE, str(f.logs.mock_calls))

    def test_invalid_embedding_does_not_become_prepared_or_successful_checkpoint(self):
        f = self.fixture()
        f.invalid_vectors = True
        with self.assertRaises(ValueError):
            f.prepare()
        self.assertNotEqual(f.rows[0]["status"], "prepared")
        self.assertNotIn("node_item_name_recognition", f.checkpoint()["completed_stages"])
        self.assertNotIn("dense_vector", f.checkpoint()["state"]["chunks"][0])
        vector_logs = [call.args for call in f.logs.info.call_args_list
                       if "node_item_name_recognition" in call.args]
        self.assertTrue(vector_logs)
        self.assertFalse(any("完成" in args[0] for args in vector_logs))
        f.calls.clear()
        f.invalid_vectors = False
        f.prepare()
        self.assertEqual(f.calls, ["node_item_name_recognition"])
        self.assertEqual(f.rows[0]["status"], "prepared")

    def test_image_warning_blocks_checkpoint_and_resume_retries_image_stage(self):
        f = self.fixture()
        f.image_warnings = ["incomplete"]
        with self.assertRaises(ValueError):
            f.prepare()
        self.assertNotIn("process_images", f.checkpoint()["completed_stages"])
        f.image_warnings = []
        f.calls.clear()
        f.prepare()
        self.assertEqual(f.calls, ["process_images", "node_document_split", "node_item_name_recognition"])

    def test_prepare_only_does_not_publish_or_claim_completed(self):
        f = self.fixture()
        publish = self.stack.enter_context(patch.object(publisher, "publish_preserving_documents"))
        self.assertTrue(f.run("--prepare-only"))
        current = f.read_manifest()
        self.assertEqual(current["files"][0]["status"], "prepared")
        self.assertEqual(current["status"], "incomplete")
        self.assertEqual(current["counts"]["prepared"], 1)
        publish.assert_not_called()
        self.assertFalse((self.root / ".batch.lock").exists())

    def test_images_require_confirmed_publication(self):
        f = self.fixture()
        images = self.stack.enter_context(patch.object(driver, "process_images", return_value={
            "image_results":[{"object_name":"fixture"}], "image_warnings":[]}))
        collect = self.stack.enter_context(patch("kb.import_process.image_retention.after_image_publication"))
        self.stack.enter_context(patch.object(publisher, "publish_preserving_documents", side_effect=[
            {"milvus_import_status":"staging"},
            {"milvus_import_status":"complete", "milvus_import_version":"offline-v1"}]))
        self.assertTrue(f.run("--prepare-only"))
        self.assertTrue(images.call_args.kwargs["version_managed"])
        collect.assert_not_called()
        self.assertFalse(f.run())
        collect.assert_not_called()
        self.assertTrue(f.run("--retry-failed"))
        collect.assert_called_once()
        self.assertEqual(collect.call_args.args[1]["milvus_import_version"], "offline-v1")
        images.assert_called_once()

    def test_publish_requires_confirmation_and_failed_retry_reuses_checkpoint(self):
        f = self.fixture()
        observed = []
        def publish(state, settings, directory):
            observed.append(f.read_manifest()["files"][0]["status"])
            return {"milvus_import_status": "staging", "chunks": state["chunks"]}
        operation = self.stack.enter_context(patch.object(publisher, "publish_preserving_documents", side_effect=publish))
        self.assertFalse(f.run())
        row = f.read_manifest()["files"][0]
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["stage"], "publish_preserving_documents")
        self.assertFalse((self.root / "tasks" / "001" / "publication.json").exists())
        self.assertEqual(observed, ["processing"])
        f.calls.clear()
        self.assertFalse(f.run())  # Explicit flag required to retry a failed row.
        self.assertEqual(operation.call_count, 1)
        operation.side_effect = lambda state, settings, directory: {
            "milvus_import_status": "complete", "milvus_import_version": "offline-v1", "chunks": state["chunks"]}
        self.assertTrue(f.run("--retry-failed"))
        current = f.read_manifest()
        self.assertEqual(current["status"], "completed")
        self.assertEqual(current["files"][0]["status"], "completed")
        self.assertEqual(current["files"][0]["import_version"], "offline-v1")
        self.assertTrue((self.root / "tasks" / "001" / "publication.json").exists())
        self.assertEqual(f.calls, [])
        self.assertNotIn(PRIVATE, str(f.logs.mock_calls))

    def test_three_failures_pause_remaining_files_and_hide_exception_body(self):
        f = self.fixture(count=4)
        f.fail_stage = "parse_pdf"
        self.assertFalse(f.run())
        current = f.read_manifest()
        self.assertEqual([row["status"] for row in current["files"]], ["failed", "failed", "failed", "pending"])
        self.assertEqual(current["counts"]["failed"], 3)
        self.assertNotIn(PRIVATE, str(f.logs.mock_calls))
        self.assertNotIn(PRIVATE, json.dumps([row.get("error") for row in current["files"]]))
        self.assertFalse((self.root / ".batch.lock").exists())

    def test_changed_pdf_is_rejected_before_any_stage(self):
        f = self.fixture()
        f.prepare()
        f.calls.clear()
        Path(f.rows[0]["source_path"]).write_bytes(b"%PDF-changed")
        with self.assertRaisesRegex(ValueError, "source_content_changed"):
            f.prepare()
        self.assertEqual(f.calls, [])

    def test_checkpoint_task_or_source_mismatch_is_rejected(self):
        f = self.fixture()
        f.prepare()
        f.calls.clear()
        valid_task = f.rows[0]["task_id"]
        f.rows[0]["task_id"] = "another-task"
        with self.assertRaisesRegex(ValueError, "checkpoint_identity_mismatch"):
            f.prepare()
        f.rows[0]["task_id"] = valid_task
        moved = self.root / "another.pdf"
        moved.write_bytes(Path(f.rows[0]["source_path"]).read_bytes())
        f.rows[0]["source_path"] = str(moved)
        with self.assertRaisesRegex(ValueError, "checkpoint_identity_mismatch"):
            f.prepare()
        self.assertEqual(f.calls, [])

    def test_existing_lock_is_not_stolen_or_deleted(self):
        f = self.fixture()
        lock = self.root / ".batch.lock"
        lock.write_text("fixture-owner", encoding="ascii")
        with self.assertRaises(FileExistsError):
            f.run("--prepare-only")
        self.assertEqual(lock.read_text(), "fixture-owner")
        self.assertEqual(f.calls, [])

    def test_invalid_manifest_never_creates_lock(self):
        f = self.fixture()
        f.path.write_text("invalid-json", encoding="utf8")
        with self.assertRaises(json.JSONDecodeError):
            f.run("--prepare-only")
        self.assertFalse((self.root / ".batch.lock").exists())

    def test_cleanup_exception_still_removes_owned_lock(self):
        f = self.fixture()
        with patch.object(driver.milvus_client, "close", side_effect=RuntimeError("cleanup failed")):
            with self.assertRaises(RuntimeError):
                f.run("--prepare-only")
        self.assertFalse((self.root / ".batch.lock").exists())
        self.assertEqual(f.read_manifest()["files"][0]["status"], "prepared")


if __name__ == "__main__":
    unittest.main(verbosity=2)
